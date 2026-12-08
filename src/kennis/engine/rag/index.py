"""Building an index, and publishing it atomically.

Every piece of the retrieval stack meets here. The loader reads a collection,
the chunker cuts it, the cache answers for the documents that have not
changed, the backend embeds the rest, and the result is staged and swapped
into place.

**The ordering is the design, and all of it is about being interrupted.**

1. The collection is refused before anything is written if there is nothing
   in it to index.
2. Vectors are asked of the cache per document and **written back per
   document**, so an interrupt costs the in-flight document rather than the
   run. A build that aborts leaves cached vectors for an index that was never
   published; that is harmless, and it is what makes the next attempt cheap.
3. Everything is staged into a temporary directory and swapped in at the end.
   Embedding a corpus takes minutes, and deleting the previous index first
   meant an interrupt left the collection with no index at all - strictly
   worse than never having run the command.
4. The pointer is written **after** the swap, never before. It is what makes
   an index findable, so writing it over a directory that is still being
   built is the one ordering that could serve a half-built index.
5. The cache is pruned last, because only a build that completed knows which
   documents are current.

The vector cache is a **sibling** of the index directory rather than a child.
The swap replaces what it stages, so a cache inside the index would be
destroyed by the build it exists to make cheap.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import numpy as np

from kennis.engine.atomic import replace_file, replacing_directory
from kennis.engine.errors import NothingToIndex
from kennis.engine.events import (
    Diagnostic,
    EventSink,
    OperationFinished,
    Outcome,
    PassagesCutShort,
    Progress,
    Severity,
)
from kennis.engine.history.repository import Repository
from kennis.engine.locking import index_lock
from kennis.engine.rag.binding import Binding, document_digest
from kennis.engine.rag.bm25 import Bm25Index
from kennis.engine.rag.cache import VectorCache
from kennis.engine.rag.chunking import chunk_document
from kennis.engine.rag.embedding import (
    Embedder,
    MeasuresInput,
    ModelBinding,
    embed_texts,
    embedder_for,
)
from kennis.engine.rag.limits import input_tokens, shortened_to_bytes
from kennis.engine.rag.loaders import Loader
from kennis.engine.rag.models import Chunk, Document

_CHUNKS_FILE: Final = "chunks.jsonl"
_BM25_DIR: Final = "bm25"
_VECTORS_FILE: Final = "embeddings.npy"
_BINDING_FILE: Final = "binding.json"
_MANIFEST_FILE: Final = "manifest.json"
_POINTER_FILE: Final = "latest.json"
_CACHE_DIR: Final = "vectors"

# The index directory name for a collection built without a dense leg.
_LEXICAL_ONLY: Final = "bm25"

# One document, its digest, and the chunks it produced - carried together
# because every later step needs all three and recomputing any of them
# would be a second source of truth.
type _Chunked = tuple[Document, str, list[Chunk]]


@dataclass(frozen=True, slots=True)
class BuildReport:
    """What one build did."""

    collection: str
    index_id: str
    index_dir: Path
    document_count: int
    # The collection's chunks. A build indexes everything, so this is
    # the collection's total and not any one document's - which is
    # what `remember` read it as, reporting a one-sentence note as
    # four chunks. Concern #344.
    chunk_count: int
    # Chunks per document, keyed by `Document.id`, for a caller that
    # wrote one document and wants to say what became of it. Free:
    # the builder already holds the chunks grouped this way, so this
    # is a `len` per entry rather than a second pass over any text.
    chunks_by_document: Mapping[str, int]
    # Documents whose vectors had to be computed. The rest came from the
    # cache, which is the whole point of having one.
    embedded_count: int
    pruned_count: int
    elapsed_seconds: float


@dataclass(frozen=True, slots=True, weakref_slot=True)
class LoadedIndex:
    """An index read back from disk, ready to be searched."""

    collection: str
    chunks: list[Chunk]
    bm25: Bm25Index
    binding: Binding
    # None for a lexical-only index.
    matrix: np.ndarray | None


def index_id_for(binding: Binding) -> str:
    """The directory name an index built with `binding` lives in.

    Derived from the embedding model alone, deliberately, so that switching
    model and switching back does not destroy either index. It does **not**
    encode the chunk parameters: `binding.json` is what detects that kind of
    disagreement, and putting the whole binding in a directory name would
    accumulate one directory per experiment.
    """
    if binding.model is None:
        return _LEXICAL_ONLY
    slug = re.sub(r"[^a-z0-9]+", "-", binding.model.model.lower()).strip("-")
    return f"{binding.model.kind}-{slug}"


def build_index(
    loader: Loader,
    *,
    index_root: Path,
    binding: Binding,
    embedder: Embedder | None = None,
    events: EventSink | None = None,
    embed_batch_size: int = 64,
    repository: Repository | None = None,
) -> BuildReport:
    """Build and publish the index for one collection.

    `embedder` is supplied by the caller so a test hands over something that
    never downloads a model; left out, one is resolved from the binding, and
    for a lexical-only binding none is needed at all.

    `repository` is the corpus's git repository, whose current commit is
    recorded as what this index was built from. Left out - by a test, or by
    a caller indexing something that is not a corpus - the manifest records
    no commit and freshness reads as unverifiable rather than as fresh.

    **Takes this collection's index lock**, raising `IndexBusy` when
    another process is already rebuilding it. Here rather than in each
    caller: design section 16 asks for the lock "held across build,
    swap and `latest.json`", and three callers each remembering to
    take it is three chances to forget. Concern #167.

    **Taken after the emptiness refusal, not before.** Everything
    ahead of that is reading - the loader and the chunker touch
    nothing - and taking the lock first would create
    `index/<collection>/` to hold the lock file, so a refused build of
    an empty collection would leave the scaffold of an index behind.
    A test says it must not, and it was right to.
    """
    started_at = time.monotonic()
    collection_root = index_root / loader.name

    # **Read before the documents are, never after.** The corpus lock is
    # released during a build (#167), so a note can be committed between
    # loading and publishing. Recorded at publish, that commit would count
    # as indexed: freshness diffs from `built_from`, so the note would never
    # be reported as missing, and an edit made meanwhile never as stale.
    # Read first, anything committed during the build is a change since it.
    built_from = repository.head() if repository else None
    documents = loader.documents(events=events)
    chunked = [
        (
            document,
            document_digest(document.text),
            chunk_document(
                document, collection=loader.name, parameters=binding.chunking
            ),
        )
        for document in documents
    ]
    chunks = [chunk for _, _, produced in chunked for chunk in produced]
    _refuse_if_empty(loader.name, documents, chunks)

    with index_lock(index_root, loader.name):
        return _publish(
            loader,
            chunked=chunked,
            chunks=chunks,
            documents=documents,
            collection_root=collection_root,
            binding=binding,
            embedder=embedder,
            events=events,
            embed_batch_size=embed_batch_size,
            built_from=built_from,
            started_at=started_at,
        )


def _publish(
    loader: Loader,
    *,
    chunked: list[tuple[Document, str, list[Chunk]]],
    chunks: list[Chunk],
    documents: Sequence[Document],
    collection_root: Path,
    binding: Binding,
    embedder: Embedder | None,
    events: EventSink | None,
    embed_batch_size: int,
    built_from: str | None,
    started_at: float,
) -> BuildReport:
    """Everything that writes, with this collection's index lock held.

    The vector cache is inside the lock as well as the swap: it is a
    directory two concurrent builds would write to at once, and it is
    the reason the lock cannot be narrowed to the swap alone.
    """
    cache = VectorCache(root=collection_root / _CACHE_DIR, binding=binding)
    matrix, embedded = _vectors_for(
        loader.name, chunked, binding, cache, embedder, embed_batch_size, events
    )

    index_id = index_id_for(binding)
    index_dir = collection_root / index_id
    with replacing_directory(index_dir) as staging:
        _write_chunks(staging / _CHUNKS_FILE, chunks)
        Bm25Index.build([chunk.text for chunk in chunks]).save(staging / _BM25_DIR)
        if matrix is not None:
            np.save(staging / _VECTORS_FILE, matrix)
        replace_file(staging / _BINDING_FILE, json.dumps(binding.recorded(), indent=2))
        replace_file(
            staging / _MANIFEST_FILE,
            json.dumps(
                {
                    "collection": loader.name,
                    "index_id": index_id,
                    "chunk_count": len(chunks),
                    # The commit this index was built from. Freshness is a
                    # diff between it and HEAD, which is O(changed files)
                    # rather than O(corpus).
                    "built_from": built_from,
                    "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    # The digests a later staleness check compares against
                    # the corpus: there is one notion of "this document's
                    # current text" in the system.
                    #
                    # **Keyed by source path, not by identifier.** Freshness
                    # starts from the paths git reports as changed, and a
                    # corpus identifier is a surrogate that no path carries -
                    # so a map keyed by it could not be looked up from a
                    # diff. For a bundle the two are the same string anyway.
                    "documents": {
                        document.source_path: digest for document, digest, _ in chunked
                    },
                },
                indent=2,
            ),
        )

    # After the swap, never before.
    replace_file(
        collection_root / _POINTER_FILE, json.dumps({"index_id": index_id}, indent=2)
    )

    pruned = cache.prune(
        keep={document.id for document, _, _ in chunked},
        digests={document.id: digest for document, digest, _ in chunked},
    )

    report = BuildReport(
        collection=loader.name,
        index_id=index_id,
        index_dir=index_dir,
        document_count=len(documents),
        chunk_count=len(chunks),
        chunks_by_document={
            document.id: len(document_chunks)
            for document, _, document_chunks in chunked
        },
        embedded_count=embedded,
        pruned_count=pruned,
        elapsed_seconds=time.monotonic() - started_at,
    )
    if events is not None:
        events.emit(
            OperationFinished(
                operation="index",
                elapsed_seconds=report.elapsed_seconds,
                counts={Outcome.CHANGED: report.chunk_count},
            )
        )
    return report


@dataclass(frozen=True, slots=True)
class IndexManifest:
    """What a published index records about how it was made.

    `built_from` is the commit freshness diffs against. **None is not an
    error**: an index built outside a repository records no commit, and the
    honest answer about such an index is that it is unverifiable rather than
    that it is fresh.
    """

    collection: str
    index_id: str
    chunk_count: int
    built_from: str | None
    built_at: str
    documents: dict[str, str]


def read_manifest(index_root: Path, collection: str) -> IndexManifest | None:
    """The manifest of the published index for `collection`, or None.

    None means there is no index, which is the state a fresh corpus is in and
    is not a fault. A caller that needs the index itself uses `load_index`,
    which refuses; this exists for the callers that need to ask whether there
    is one - `corpus status` above all, which must be answerable on a corpus
    that has never been indexed.

    A pointer that names a directory which is not there returns None too: the
    pointer is written after the swap, so the only way to see that pairing is
    a corpus somebody deleted a directory out of, and the truthful answer is
    still that there is no index to report on.
    """
    collection_root = index_root / collection
    pointer_path = collection_root / _POINTER_FILE
    if not pointer_path.is_file():
        return None

    index_id = str(json.loads(pointer_path.read_text(encoding="utf-8"))["index_id"])
    manifest_path = collection_root / index_id / _MANIFEST_FILE
    if not manifest_path.is_file():
        return None

    recorded = json.loads(manifest_path.read_text(encoding="utf-8"))
    built_from = recorded.get("built_from")
    return IndexManifest(
        collection=str(recorded["collection"]),
        index_id=str(recorded["index_id"]),
        chunk_count=int(recorded["chunk_count"]),
        built_from=str(built_from) if built_from else None,
        built_at=str(recorded["built_at"]),
        documents={
            str(key): str(value)
            for key, value in dict(recorded.get("documents", {})).items()
        },
    )


def published_files(index_root: Path, collection: str) -> list[Path]:
    """The pointer for `collection` and the manifest it names, which are
    what `read_manifest` reads - for a caller that asks whether either has
    changed without reading them."""
    pointer = index_root / collection / _POINTER_FILE
    try:
        named = str(json.loads(pointer.read_text(encoding="utf-8"))["index_id"])
    except (OSError, ValueError, KeyError, TypeError):
        return [pointer]
    return [pointer, index_root / collection / named / _MANIFEST_FILE]


def read_binding(index_root: Path, collection: str) -> Binding | None:
    """How the published index for `collection` was built, or None.

    Without loading the chunks, the BM25 tables or the vectors: a settings
    page asks this of every collection to say which model each index keeps
    using after the setting has changed, and the binding is a few hundred
    bytes beside megabytes. None on the same terms as `read_manifest`.
    """
    collection_root = index_root / collection
    pointer_path = collection_root / _POINTER_FILE
    if not pointer_path.is_file():
        return None
    index_id = str(json.loads(pointer_path.read_text(encoding="utf-8"))["index_id"])
    binding_path = collection_root / index_id / _BINDING_FILE
    if not binding_path.is_file():
        return None
    return Binding.from_recorded(json.loads(binding_path.read_text(encoding="utf-8")))


def load_index(index_root: Path, collection: str) -> LoadedIndex:
    """Read back the published index for `collection`."""
    index_dir = _published_dir(index_root, collection)
    chunks = _read_chunks(index_dir)
    binding = Binding.from_recorded(
        json.loads((index_dir / _BINDING_FILE).read_text(encoding="utf-8"))
    )
    vectors_path = index_dir / _VECTORS_FILE
    matrix = (
        np.load(vectors_path, allow_pickle=False) if vectors_path.is_file() else None
    )
    return LoadedIndex(
        collection=collection,
        chunks=chunks,
        bm25=Bm25Index.load(index_dir / _BM25_DIR, count=len(chunks)),
        binding=binding,
        matrix=matrix,
    )


def load_chunks(index_root: Path, collection: str) -> list[Chunk]:
    """The published index's chunks alone, for a reader that needs their
    text and not the search structures: a docs index's vectors are hundreds
    of megabytes (#626)."""
    return _read_chunks(_published_dir(index_root, collection))


def _read_chunks(index_dir: Path) -> list[Chunk]:
    return [
        Chunk.model_validate_json(line)
        for line in (index_dir / _CHUNKS_FILE).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def published_directory(index_root: Path, collection: str) -> Path:
    """The directory of `collection`'s published build, which a reader may
    keep what it derives from that build beside (`annotation-links.json`);
    raises `NothingToIndex` when there is none."""
    return _published_dir(index_root, collection)


def _published_dir(index_root: Path, collection: str) -> Path:
    collection_root = index_root / collection
    pointer_path = collection_root / _POINTER_FILE
    if not pointer_path.is_file():
        raise NothingToIndex(
            f"the '{collection}' collection has no index yet",
            resolution=f"kennis corpus index --collection {collection}",
        )
    index_id = str(json.loads(pointer_path.read_text(encoding="utf-8"))["index_id"])
    index_dir = collection_root / index_id
    # Only the pointer and the binding are in history, so a corpus restored
    # from a backup, or checked out afresh, names an index this machine has
    # not built. That is an index to build, not a damaged one.
    if not (index_dir / _CHUNKS_FILE).is_file():
        raise NothingToIndex(
            f"the '{collection}' collection's index has not been built here",
            resolution=f"kennis corpus index --collection {collection}",
        )
    return index_dir


def _refuse_if_empty(
    collection: str, documents: Sequence[Document], chunks: Sequence[Chunk]
) -> None:
    """Refuse before anything is written, with the reason that is true.

    Two distinct conditions that deserve different messages: a collection
    with no documents, and a collection whose documents hold no text. Both
    would otherwise surface from inside bm25s's vocabulary build.
    """
    if not documents:
        raise NothingToIndex(
            f"the '{collection}' collection is empty, so there is nothing to index"
        )
    if not chunks:
        raise NothingToIndex(
            f"the '{collection}' collection has {len(documents)} documents and no "
            "text in any of them"
        )


def _vectors_for(
    collection: str,
    chunked: Sequence[_Chunked],
    binding: Binding,
    cache: VectorCache,
    embedder: Embedder | None,
    batch_size: int,
    events: EventSink | None,
) -> tuple[np.ndarray | None, int]:
    """The matrix for every chunk, in chunk order, and how much was computed.

    **Row `i` belongs to chunk `i`**, whatever mixture of cache hits and
    misses produced it. Documents are walked in order and each contributes
    either its cached block or a freshly computed one, so the two can never
    interleave wrongly.

    Embedding is per document rather than one call for the whole batch. That
    is what makes the per-document cache write meaningful: vectors that exist
    only inside a pending call cannot be kept when it is interrupted.
    """
    if binding.model is None:
        return None, 0

    active = (
        embedder if embedder is not None else embedder_for(binding.model, events=events)
    )
    blocks: list[np.ndarray] = []
    embedded = 0
    total = sum(len(produced) for _, _, produced in chunked)
    done = 0
    fitting = _InputFit.for_model(binding.model, active)
    if events is not None:
        events.emit(Progress(operation="index", completed=0, total=total))

    for document, digest, produced in chunked:
        cached = cache.get(document.id, digest)
        # A stored block whose height does not match this document's chunk
        # count is treated as a miss. It should be impossible - the digest
        # and the parameters are both in the key - but what it prevents is
        # the silent misalignment of every row after it.
        if cached is not None and cached.shape[0] == len(produced):
            blocks.append(cached)
        else:
            block = embed_texts(
                binding.model,
                fitting.prepared([chunk.text for chunk in produced]),
                embedder=active,
                batch_size=batch_size,
                events=events,
                role="document",
            )
            cache.put(document.id, digest, block)
            blocks.append(block)
            embedded += 1
        done += len(produced)
        if events is not None:
            events.emit(Progress(operation="index", completed=done, total=total))

    if fitting.cut and events is not None:
        events.emit(
            Diagnostic(
                severity=Severity.WARNING,
                detail=PassagesCutShort(
                    collection=collection,
                    model=binding.model.model,
                    limit=fitting.limit or 0,
                    count=fitting.cut,
                    total=fitting.seen,
                    shortened=fitting.shortens,
                ),
            )
        )

    # A document with no chunks gives a block with no rows and no columns,
    # which cannot stand beside the others. It adds no rows, so leaving it
    # out keeps row `i` on chunk `i`.
    filled = [block for block in blocks if block.shape[0]]
    stacked = np.vstack(filled) if filled else np.zeros((0, 0), dtype=np.float32)
    return stacked, embedded


@dataclass(slots=True)
class _InputFit:
    """What one build does about passages longer than its model reads (#577).

    For a byte-level tokenizer with a known limit (OpenAI's), each passage
    is cut to that many bytes, which cannot be refused for length. For an
    embedder that measures (fastembed's), the passages it will truncate are
    counted. Anything else is sent as it is and counted as nothing, because
    there is nothing to count it with.
    """

    limit: int | None
    shortens: bool
    measurer: MeasuresInput | None
    cut: int = 0
    seen: int = 0

    @classmethod
    def for_model(cls, model: ModelBinding, embedder: Embedder) -> _InputFit:
        if model.kind == "openai":
            return cls(
                limit=input_tokens(model.kind, model.model),
                shortens=True,
                measurer=None,
            )
        if isinstance(embedder, MeasuresInput):
            return cls(limit=embedder.input_limit(), shortens=False, measurer=embedder)
        return cls(limit=None, shortens=False, measurer=None)

    def prepared(self, texts: list[str]) -> list[str]:
        """`texts` as they are sent, counting the ones not read whole."""
        self.seen += len(texts)
        if self.shortens and self.limit is not None:
            sent, shortened = shortened_to_bytes(texts, self.limit)
            self.cut += shortened
            return sent
        if self.measurer is not None:
            self.cut += self.measurer.overflowing(texts)
        return texts


def _write_chunks(path: Path, chunks: Sequence[Chunk]) -> None:
    """One JSON object per line, in chunk order.

    Line-delimited rather than one array so that the file can be read back
    without holding the whole of it as a parsed structure twice.
    """
    path.write_text(
        "".join(f"{chunk.model_dump_json()}\n" for chunk in chunks),
        encoding="utf-8",
        newline="\n",
    )
