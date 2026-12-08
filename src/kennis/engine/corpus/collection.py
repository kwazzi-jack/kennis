"""One corpus collection: what is in it, and how a handle finds a document.

A document is addressed by an opaque surrogate identifier, but what people and
curated notes actually write down is a citekey, an arXiv identifier, a DOI, a
`project/page` pair or a title. Resolving those keeps such references working
without giving up the identifier's stability across renames.

Two rules make resolution safe rather than merely convenient:

- **The literal identifier is tried first**, so a real identifier is never
  shadowed by a document whose citekey happens to spell it.
- **A key that two documents share is dropped**, not resolved arbitrarily. An
  ambiguous alias addresses nothing, which is the honest answer and the one a
  reader can act on; guessing would silently hand back the wrong paper.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from kennis.engine.corpus.document import (
    Document,
    DocumentFacts,
    inspect_document,
    read_document,
    remove_document,
)
from kennis.engine.corpus.layout import collection_root, iter_documents
from kennis.engine.corpus.schema import (
    DocsFrontmatter,
    LiteratureFrontmatter,
)
from kennis.engine.errors import DocumentInvalid, DocumentNotFound


@dataclass(frozen=True, slots=True)
class CollectionContents:
    """What one walk of a collection found.

    Two lists rather than one, because the second is not an error condition
    but a fact about the corpus: these documents are there, kennis cannot read
    them, and every caller has to decide what that means for it. A reader
    skips them; `corpus status` reports them; a repair verb would act on them.
    """

    documents: list[Document]
    unreadable: list[DocumentFacts]


@dataclass(frozen=True, slots=True)
class Collection:
    """The documents under one collection of a corpus.

    Nothing is cached: `documents()` walks and re-validates on every call.
    That is the right default for an operation preparing in a mirror
    nobody else writes to (14e), and it means a caller can never read a
    document that was deleted underneath it. An index is what makes repeated
    reads cheap, and it arrives with search.
    """

    root: Path
    name: str
    _path: Path = field(init=False, repr=False)

    def __post_init__(self) -> None:
        # `collection_root` is what refuses an unknown collection name, so
        # constructing a Collection is where that failure surfaces rather than
        # at the first walk.
        object.__setattr__(self, "_path", collection_root(self.root, self.name))

    @property
    def path(self) -> Path:
        """The directory this collection's documents live under."""
        return self._path

    def contents(self) -> CollectionContents:
        """Every document, in two parts: the ones that read and the ones that
        did not.

        Named so a caller cannot take the documents without seeing that there
        is another half. A corpus with one broken document is a thing to be
        told about, not to be silently served nine tenths of - but being told
        must not cost the operation, which is what raising on the first
        failure did.

        One walk. A document that validates is parsed once; one that does not
        is inspected a second time to recover what can be known about it,
        which is the cheap case because there are few of them.
        """
        documents: list[Document] = []
        unreadable: list[DocumentFacts] = []
        for location in iter_documents(self._path):
            try:
                documents.append(read_document(location.md_path, collection=self.name))
            except DocumentInvalid:
                unreadable.append(
                    inspect_document(location.md_path, collection=self.name)
                )
        return CollectionContents(documents=documents, unreadable=unreadable)

    def survey(self) -> list[DocumentFacts]:
        """Every document, read as far as it can be read.

        The lenient counterpart to `documents()`. It never raises, so one
        hand-edited note cannot cost every other operation on the collection;
        a document it could not validate comes back carrying a `problem` for
        the caller to report rather than swallow.

        Used where a batch needs the identifiers and checksums already in use
        - those are plain YAML keys, and reserving them does not require the
        documents around them to be valid.
        """
        return [
            inspect_document(location.md_path, collection=self.name)
            for location in iter_documents(self._path)
        ]

    def aliases(self) -> dict[str, str]:
        """Human-writable keys mapped to surrogate identifiers.

        Built from the walk in one pass. Lowercased variants are included so
        casing need not be remembered exactly. A key that would map to two
        different documents is absent entirely.
        """
        return self._aliases_of(self.contents().documents)

    @staticmethod
    def _aliases_of(documents: Sequence[Document]) -> dict[str, str]:
        """The alias map over documents already read, so `resolve` can build
        it from the walk it has already done."""
        candidates: dict[str, set[str]] = {}

        def record(key: object, document_id: str) -> None:
            if not isinstance(key, str) or not key:
                return
            for variant in (key, key.lower()):
                candidates.setdefault(variant, set()).add(document_id)

        for document in documents:
            for key in _alias_keys(document):
                record(key, document.id)

        return {
            key: next(iter(identifiers))
            for key, identifiers in candidates.items()
            if len(identifiers) == 1
        }

    def resolve(self, handle: str) -> Document:
        """The document `handle` addresses, by identifier or by alias.

        Raises `DocumentNotFound` when nothing matches, and equally when the
        handle is ambiguous - two documents sharing a key make that key
        useless, and the answer is that it addresses nothing.

        Raises `DocumentInvalid` when the handle names a document that is
        there but cannot be read. Its identifier is a plain YAML key and so is
        still known, and answering `DocumentNotFound` would send the reader
        looking for a document that exists.
        """
        return resolve_in(self.contents(), handle, collection=self.name)

    def remove(self, document: Document) -> None:
        """Delete one document and its assets."""
        remove_document(document)


def resolve_in(
    contents: CollectionContents, handle: str, *, collection: str
) -> Document:
    """The document `handle` addresses among `contents`, by identifier or by
    alias: `Collection.resolve`'s rule, for a reader holding a walk already
    (`holdings.held_contents`)."""
    for document in contents.documents:
        if document.id == handle:
            return document

    for facts in contents.unreadable:
        if facts.identifier == handle and facts.problem:
            raise DocumentInvalid(facts.problem)

    aliases = Collection._aliases_of(contents.documents)
    resolved = aliases.get(handle) or aliases.get(handle.lower())
    if resolved is not None:
        for document in contents.documents:
            if document.id == resolved:
                return document

    raise DocumentNotFound(f"no document '{handle}' in the {collection} collection")


def _alias_keys(document: Document) -> list[str]:
    """Every human-writable key one document answers to.

    The title is included because it is what a reader writes down when they
    have nothing else, and it is also the key most likely to be ambiguous -
    which is exactly why ambiguity drops the key rather than picking a winner.

    The filename is included with and without its extension, because it is
    what `corpus tree` shows and what a shell completes: someone looking at
    the directory has that name in front of them and no other. A wrapped
    document's file is always `content.md`, so the name used is the wrapper
    directory's - which is the name that appears in a listing either way.
    """
    frontmatter = document.frontmatter
    on_disk = (document.wrapper_dir or document.md_path).name
    keys: list[str] = [frontmatter.title, on_disk, on_disk.removesuffix(".md")]
    if isinstance(frontmatter, LiteratureFrontmatter):
        keys += [
            frontmatter.bib.citekey,
            frontmatter.bib.arxiv_id or "",
            frontmatter.bib.doi or "",
            frontmatter.bib.bibcode or "",
            frontmatter.bib.local or "",
            # The identifier as it was given, prefix and all - `local:<name>`,
            # `arxiv:<id>` - since that is what the reader typed to add it.
            frontmatter.id_from or "",
        ]
    elif isinstance(frontmatter, DocsFrontmatter):
        docs = frontmatter.docs
        keys.append(f"{docs.project}/{docs.page}")
        if docs.version is not None:
            keys.append(f"{docs.project}/{docs.version}/{docs.page}")
    return [key for key in keys if key]
