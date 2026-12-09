"""Searching one scope: where the index is, which mode it can run.

Beside `context.py` and `logs.py`, and there for the same reason
concern #292 gives: these are questions every front end asks and no
front end owns. The MCP server had them privately; the graphical
interface asks exactly the same ones and may not import the server,
so keeping them there would have made one front end the other's
library - which design section 20 says none of them is.

The command line is deliberately not moved onto this. It sweeps every
scope and reports which it skipped and why, which is a different
operation from "search this one and fail if it has no index".
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast, get_args

from kennis.context import Context, existing_corpus, resolve_context
from kennis.engine.context.groups import (
    CONTEXT_COLLECTION,
    is_bundle_group,
    project_group,
)
from kennis.engine.context.projects import project_names
from kennis.engine.corpus.collection import Collection
from kennis.engine.docs.versions import excluded_versions, project_versions
from kennis.engine.errors import (
    ContextNotFound,
    KennisError,
    NothingToIndex,
    SettingsError,
)
from kennis.engine.rag.models import Chunk, ChunkPredicate, Filter, SearchResult
from kennis.engine.rag.modes import Mode
from kennis.engine.settings import default_scopes
from kennis.engine.tags import ANNOTATIONS_SCOPE
from kennis.render.hits import Hit
from kennis.scopes import MAX_TOP_K, SCOPE_NAMES

if TYPE_CHECKING:
    from kennis.engine.annotations import AnnotationStore, Span
    from kennis.engine.rag.index import LoadedIndex

# The most a caller may ask for. A ceiling rather than a validation
# error: a caller asking for 500 wants "lots", and refusing them is
# less useful than giving them the most that is sensible.

_LOG: Final = logging.getLogger("kennis.retrieval")


def context_for(collection: str) -> Context:
    """The context a search of `collection` runs in.

    The bundle scope resolves a project and the others require a
    corpus, which is the one thing that differs between them.
    """
    return resolve_context() if collection == CONTEXT_COLLECTION else existing_corpus()


def search_scope(
    collection: str,
    question: str,
    top_k: int = 5,
    versions: Sequence[str] = (),
    *,
    bundle: Path | None,
    others: Sequence[Path] = (),
    tags: Sequence[str] = (),
) -> list[Hit]:
    """The best hits for `question` in exactly one scope.

    Raises `ContextNotFound` outside a project when the scope is the
    bundle, and `NothingToIndex` when the scope has no index. **A
    named scope with no index is an error here**, where the command
    line's sweep skips it: a caller asking about one scope and told
    "no hits" for an index that was never built has been told
    something false.
    """
    from kennis.engine.rag.embedding import address_for
    from kennis.engine.rag.search import search

    context = context_for(collection)
    if collection == CONTEXT_COLLECTION:
        # This project's bundle and each other project asked for: an
        # agent's lines carry each hit's handle, which says which it is.
        found = sweep(
            question,
            scopes=[CONTEXT_COLLECTION],
            named=True,
            top_k=max(1, min(top_k, MAX_TOP_K)),
            bundle=bundle,
            others=others,
            tags=tags,
        )
        return [hit for hits in found.groups.values() for hit in hits]
    index = index_for(context, collection, bundle=bundle)
    # Kept to the corpus's tags, as a sweep keeps each group (#625).
    within = _tags_asked(context, tags, ()).within(context.corpus_root, index)
    model = index.binding.model.model if index.binding.model else None
    running = mode_for(context, index, collection)
    wanted = max(1, min(top_k, MAX_TOP_K))
    choice = (
        versions_left_out(context, versions)
        if collection == "docs"
        else VersionChoice(left_out=(), breadth=1)
    )
    host = address_for(
        index.binding.model.kind if index.binding.model else "",
        context.settings.embedding,
    )
    results = search(
        index,
        question,
        top_k=wanted * choice.breadth,
        # An agent sees each project's current docs version, as a person
        # does, unless it names others (#489).
        filters=_with_versions(None, choice.left_out),
        mode=running,
        host=host,
        within=within,
    )
    hits = with_unrelated_reference(
        [Hit(collection=collection, result=result, model=model) for result in results],
        index,
        host=host,
    )
    return merged_across_versions(hits)[:wanted] if collection == "docs" else hits


def index_for(context: Context, collection: str, *, bundle: Path | None) -> LoadedIndex:
    """The collection's index, or the bundle's for the context scope.

    `bundle` is the one the client found (#508); None is outside a
    project, where the context scope has no index to give.
    """
    from kennis.engine.context.index import load_bundle_index
    from kennis.held_indexes import corpus_index

    if collection == CONTEXT_COLLECTION:
        if bundle is None:
            raise ContextNotFound
        return load_bundle_index(bundle)
    # Kept between searches as `retrieval.index_memory` says (#9): reading
    # one is most of a search's time.
    return corpus_index(context, collection)


def mode_for(context: Context, index: LoadedIndex, collection: str) -> Mode:
    """The mode this index can actually run.

    A bundle has its own setting, because a dense bundle index costs
    what `retrieval.context_method` exists to avoid. Either way an
    index with no vectors runs lexically rather than failing: a fresh
    install may have no embedding backend at all.
    """
    asked = (
        context.settings.retrieval.context_method
        if collection == CONTEXT_COLLECTION
        else context.settings.retrieval.corpus_method
    )
    if index.matrix is None:
        return "bm25"
    return "bm25" if asked == "bm25" else "dense" if asked == "dense" else "hybrid"


def chunk_range(
    context: Context,
    collection: str,
    document_id: str,
    chunk_index: int,
    *,
    bundle: Path | None,
) -> tuple[int, int] | None:
    """Where one chunk of one document starts and ends, in characters.

    `Chunk` records `char_start` and `char_end` when the index is
    built, so this is a lookup and not a computation - which is why
    a reader can mark a passage exactly without re-chunking anything.

    `None` rather than an exception for every way of not finding it:
    an absent index, an unindexed document and a chunk number typed
    into a query string are three different situations with one
    answer for the caller, which is to show the document unmarked.
    The reader must not lose the page over the mark.

    Here rather than in a front end because it is the same question
    #292's other two were: every front end that shows a document
    beside a search result will ask it, and none of them owns it.
    """
    for chunk in document_chunks(context, collection, document_id, bundle=bundle):
        if chunk.chunk_index == chunk_index:
            return (chunk.char_start, chunk.char_end)
    return None


def document_chunks(
    context: Context, collection: str, document_id: str, *, bundle: Path | None
) -> list[Chunk]:
    """One document's chunks in the index, in order, or none.

    None for the same reasons `chunk_range` finds nothing: no index, or
    a document it does not hold. Whether the offsets can still be
    trusted is the caller's question, because it is a question about
    freshness and this reads only the index.
    """
    try:
        index = index_for(context, collection, bundle=bundle)
    except KennisError:
        return []
    return sorted(
        (chunk for chunk in index.chunks if chunk.document_id == document_id),
        key=lambda chunk: chunk.chunk_index,
    )


@dataclass(frozen=True, slots=True)
class Skipped:
    """A scope that was not searched, and the command that changes that.

    **No sentence.** The words are `render/`'s, because a value that
    already carries the facts as fields must not also carry a
    sentence built from them: the command line groups two skips onto
    one line and a page lists them, and neither could if the phrase
    arrived pre-made. Concern #81.

    The resolution is carried rather than derived from the name,
    because one name has two commands behind it. A corpus collection
    with no index wants `kennis corpus index --collection <name>`; a
    bundle wants `kennis context index`. Printing the corpus command
    for a machine with no corpus hands the reader a line that runs
    and does nothing - rule 4.4's failure in its weaker form.
    """

    name: str
    resolution: str


@dataclass(frozen=True, slots=True)
class OtherModel:
    """A scope whose index was built with a model other than the one the
    configuration names, searched with its own (issue #16).

    Said because its meaning is that model's, which is not what the reader
    configured, and with the command that builds it again with theirs.
    Fields only, as `Skipped` is (#81).
    """

    name: str
    built_backend: str
    built_model: str
    configured_backend: str
    configured_model: str
    resolution: str


@dataclass(frozen=True, slots=True)
class Unembedded:
    """A scope whose model could not embed the question, so it was matched
    by keywords only and the other scopes were searched as usual (issue #16).

    `reason` is the refusal's own message, which is text a `KennisError`
    carries rather than a sentence composed here (#81).
    """

    name: str
    reason: str
    resolution: str | None


@dataclass(frozen=True, slots=True)
class Sweep:
    """What searching several scopes at once came to.

    `groups` is keyed in the reader's order - the scopes
    `retrieval.default_collections` lists, then any others in
    `SCOPE_NAMES` order (#669) - and **never sorted by best hit**. Ranking
    collections against each other would put the
    cross-collection comparison back in through the layout, and it is
    the comparison the labelled bands exist to prevent: an absolute
    cosine and a position relative to this query's best lexical hit
    are different measurements, and each collection's lexical band is
    relative to its own best.

    `degraded` names the scopes that ran lexically although more was
    asked of them. Carried rather than printed, because `retrieval`
    may not import a front end - which is the whole reason the sweep
    could not simply be moved as it stood.

    `left_out` names the scopes a default search did not cover because
    the reader's setting leaves them out. Not `skipped`: nothing is wrong
    with them and no command mends it; naming one searches it.

    `other_models` and `unembedded` name the scopes searched with a model
    other than the configured one, and those whose model could not be used
    at all (issue #16).
    """

    groups: dict[str, list[Hit]]
    searched: tuple[str, ...]
    skipped: tuple[Skipped, ...]
    degraded: tuple[str, ...]
    other_models: tuple[OtherModel, ...] = ()
    unembedded: tuple[Unembedded, ...] = ()
    left_out: tuple[str, ...] = ()


def sweep(
    question: str,
    *,
    scopes: Sequence[str] | None,
    named: bool,
    top_k: int | None = None,
    filters: list[Filter] | None = None,
    mode: str | None = None,
    versions: Sequence[str] = (),
    bundle: Path | None,
    others: Sequence[Path] = (),
    tags: Sequence[str] = (),
    owners: Sequence[str] = (),
) -> Sweep:
    """Search every scope in `scopes` that can be searched.

    `named` is the difference between a scope the reader asked for
    and one swept into, and it cannot be inferred from the count: a
    missing index is fatal for the first and ordinary for the second.
    Answering a reader who asked for `docs` with hits from elsewhere
    answers a different question than the one they put.

    `scopes=None` is the default search: the scopes the setting
    `retrieval.default_collections` lists and no others, the rest named
    in `left_out` (#669). Scopes given are searched as given. Either way
    the groups come in the setting's order.

    Raises when nothing at all could be searched, rather than
    returning an empty sweep. "No passages matched" for a corpus that
    was never indexed tells the reader their corpus is empty, which
    is a different and wrong conclusion.

    Moved here from the command line, which held it privately while
    `mode_for` stated the same mode rule beside it. Concern #314.

    `versions` is the reader's choice of docs versions, as
    `excluded_versions` reads it; nothing chosen searches each project's
    current one, so an ordinary search holds one copy of a page (#489).

    `bundle` is the project's bundle as the client found it, or None
    outside a project (#508). `others` are the other projects' bundles a
    search across projects reads too, each its own group (14g).

    `tags` keeps only the chunks every one of them names, in each store's
    own tags: the corpus's for its collections, each project's for its
    context (#625). A tag no store holds is refused rather than answered
    with nothing, which would read as "no passage matched".

    `owners` keeps only what the user, `user`, or a pack, `pack:<id>`,
    owns; a context file and an annotation on one are the user's. An
    owner that owns no document is refused, for the same reason a tag is.
    """
    if scopes is None and named:
        raise ValueError("a search given no scopes cannot be named: it names none")
    wants_corpus = scopes is None or any(
        scope != CONTEXT_COLLECTION for scope in scopes
    )
    # Required only when a corpus scope was *named*. Under a sweep a
    # missing corpus is the same kind of absence as a missing index,
    # which is what lets a search work inside a project on a machine
    # that has never run `corpus init`.
    context = existing_corpus() if wants_corpus and named else resolve_context()
    corpus_exists = (context.corpus_root / ".git").is_dir()
    wanted = top_k or context.settings.retrieval.default_top_k
    searched: list[str] = []
    skipped: list[Skipped] = []
    degraded: list[str] = []
    groups: dict[str, list[Hit]] = {}
    listed = default_scopes(context.settings.retrieval.default_collections)
    asked = listed if scopes is None else tuple(scopes)
    left_out = (
        tuple(scope for scope in SCOPE_NAMES if scope not in listed)
        if scopes is None
        else ()
    )
    # The reader's order for every search, named or not, so that two
    # collections are never shown one way by default and another by name.
    in_order = (*listed, *(scope for scope in SCOPE_NAMES if scope not in listed))
    choice = (
        versions_left_out(context, versions)
        if "docs" in asked
        else VersionChoice(left_out=(), breadth=1)
    )

    tagged = _tags_asked(context, tags, [bundle, *others])
    filters = _with_owners(context, filters, owners)
    found = _Gathered(groups, searched, skipped, degraded, [], [])
    for name in [scope for scope in in_order if scope in asked]:
        if name == ANNOTATIONS_SCOPE:
            _sweep_annotations(
                context,
                question,
                bundles=[one for one in (bundle, *others) if one is not None],
                home=bundle,
                into=found,
                wanted=wanted,
                filters=filters,
                mode=mode,
                tagged=tagged,
                named=named,
            )
            continue
        if name == CONTEXT_COLLECTION:
            _sweep_context(
                context,
                question,
                home=bundle,
                others=others,
                named=named,
                corpus_exists=corpus_exists,
                into=found,
                wanted=wanted,
                filters=filters,
                mode=mode,
                tagged=tagged,
            )
            continue
        index = _load(context, name, bundle=bundle, named=named)
        if index is None:
            unsearched = _why_skipped(
                name, context=context, corpus_exists=corpus_exists, bundle=bundle
            )
            if unsearched is not None:
                skipped.append(unsearched)
            continue
        found.add(
            name,
            _hits_in(
                context,
                index,
                name,
                question,
                wanted=wanted,
                filters=filters,
                mode=mode,
                choice=choice,
                rebuild=f"kennis corpus index --collection {name}",
                within=tagged.within(context.corpus_root, index),
                marked=tagged.marked(context.corpus_root, index),
            ),
        )

    if not searched:
        raise nothing_to_search(skipped, corpus_exists=corpus_exists)
    return Sweep(
        groups=groups,
        searched=tuple(searched),
        skipped=tuple(skipped),
        degraded=tuple(degraded),
        other_models=tuple(found.other_models),
        unembedded=tuple(found.unembedded),
        left_out=left_out,
    )


@dataclass(frozen=True, slots=True)
class _Searched:
    """One group's search: its hits, whether it ran lexically although more
    was asked of it, and what it says about the model it used."""

    hits: list[Hit]
    fell_back: bool
    other_model: OtherModel | None
    unembedded: Unembedded | None


@dataclass(frozen=True, slots=True)
class _Gathered:
    """What a sweep has found so far, appended to in the reader's order."""

    groups: dict[str, list[Hit]]
    searched: list[str]
    skipped: list[Skipped]
    degraded: list[str]
    other_models: list[OtherModel]
    unembedded: list[Unembedded]

    def add(self, name: str, found: _Searched) -> None:
        self.searched.append(name)
        if found.fell_back:
            self.degraded.append(name)
        if found.other_model is not None:
            self.other_models.append(found.other_model)
        if found.unembedded is not None:
            self.unembedded.append(found.unembedded)
        if found.hits:
            self.groups[name] = found.hits


def _sweep_context(
    context: Context,
    question: str,
    *,
    home: Path | None,
    others: Sequence[Path],
    named: bool,
    corpus_exists: bool,
    into: _Gathered,
    wanted: int,
    filters: list[Filter] | None,
    mode: str | None,
    tagged: _Tagged,
) -> None:
    """The context scope: the project the search was run from, as
    `context`, and each other project asked for, as `context:<name>`.

    A declared pack's context is in each project's bundle as copies its
    sync wrote (#624), so it is searched with the project's own files and
    has no group of its own.
    """
    from kennis.engine.context.bundle import BUNDLE_DIRNAME
    from kennis.engine.context.notes import indexed_documents

    homes = [home] if home is not None else []
    resolved_home = home.resolve() if home is not None else None
    elsewhere = list(
        dict.fromkeys(bundle for bundle in others if bundle.resolve() != resolved_home)
    )
    names = project_names(elsewhere)
    if home is None and not elsewhere and named:
        raise ContextNotFound
    lone = named and not elsewhere
    for bundle in homes + elsewhere:
        mine = bundle is home
        group = CONTEXT_COLLECTION if mine else project_group(names[bundle])
        index = _load(context, CONTEXT_COLLECTION, bundle=bundle, named=mine and lone)
        if index is None:
            if mine:
                unsearched = _why_skipped(
                    CONTEXT_COLLECTION,
                    context=context,
                    corpus_exists=corpus_exists,
                    bundle=bundle,
                )
            else:
                unsearched = (
                    Skipped(group, f"kennis context index --project {names[bundle]}")
                    if indexed_documents(bundle)
                    else None
                )
            if unsearched is not None:
                into.skipped.append(unsearched)
            continue
        searched = _hits_in(
            context,
            index,
            group,
            question,
            wanted=wanted,
            filters=filters,
            mode=mode,
            choice=_NO_VERSIONS,
            rebuild=(
                "kennis context index"
                if mine
                else f"kennis context index --project {names[bundle]}"
            ),
            within=tagged.within(bundle, index),
            marked=tagged.marked(bundle, index),
        )
        # Where the file is, as the reader is told: this project's from
        # its own root, another project's whole. The name is asked after
        # the load, which records the project, so a link names it as the
        # list does (#623).
        place = BUNDLE_DIRNAME if mine else str(bundle)
        project = project_names([bundle])[bundle] if mine else names[bundle]
        into.add(
            group,
            replace(
                searched,
                hits=[
                    replace(hit, place=place, project=project) for hit in searched.hits
                ],
            ),
        )


def _sweep_annotations(
    context: Context,
    question: str,
    *,
    bundles: Sequence[Path],
    home: Path | None,
    into: _Gathered,
    wanted: int,
    filters: list[Filter] | None,
    mode: str | None,
    tagged: _Tagged,
    named: bool,
) -> None:
    """The comments on annotations, as one group of hits (#50, unit 3).

    **Swept into only where a store exists**, so a machine with no index
    and no annotation is still told there is nothing to search, rather
    than that nothing matched; named, it is searched and finds nothing,
    because "the corpus is empty" is false of a corpus with no comment
    yet. Lexical always: a mode asking for meaning by name
    is reported as having fallen back, as a bundle's is, and no mode asks
    nothing of it.
    """
    from kennis.engine.annotations import ANNOTATIONS_FILENAME
    from kennis.engine.context.bundle import BUNDLE_DIRNAME
    from kennis.engine.rag.search import RRF_K
    from kennis.render.hits import AnnotationShown
    from kennis.tagging import comments_matching

    stores = [context.corpus_root, *bundles]
    if not named and not any(
        (root / ANNOTATIONS_FILENAME).is_file() for root in stores
    ):
        return
    found = comments_matching(
        context,
        bundles,
        question,
        top_k=wanted,
        tags=tagged.names,
        filters=filters,
    )
    hits: list[Hit] = []
    for comment in found:
        target = comment.target
        hits.append(
            Hit(
                collection=ANNOTATIONS_SCOPE,
                result=SearchResult(
                    chunk=Chunk(
                        id=f"{ANNOTATIONS_SCOPE}:{target.annotation}",
                        collection=ANNOTATIONS_SCOPE,
                        document_id=target.document,
                        chunk_index=target.chunk or 0,
                        text=comment.comment,
                        source_path="",
                        char_start=0,
                        char_end=len(comment.comment),
                        metadata=(
                            {} if target.title is None else {"title": target.title}
                        ),
                    ),
                    # The fused score a one-legged search gives its hits.
                    score=1.0 / (RRF_K + comment.rank),
                    bm25_rank=comment.rank,
                    bm25_score=comment.score,
                ),
                model=None,
                place=(
                    ""
                    if comment.bundle is None
                    else BUNDLE_DIRNAME
                    if comment.bundle == home
                    else str(comment.bundle)
                ),
                project=target.project or "",
                annotation=AnnotationShown(
                    id=target.annotation,
                    quote=target.quote,
                    tags=comment.tags,
                    state=target.state,
                    chunk=target.chunk,
                    link=target.link,
                    collection=target.collection,
                ),
            )
        )
    into.add(
        ANNOTATIONS_SCOPE,
        _Searched(
            hits=hits,
            fell_back=mode is not None and mode != "bm25",
            other_model=None,
            unembedded=None,
        ),
    )


@dataclass(frozen=True, slots=True)
class _Tagged:
    """The tags a sweep keeps, and each store's tags, read once."""

    names: tuple[str, ...]
    stores: dict[Path, AnnotationStore]

    def within(self, root: Path, index: LoadedIndex) -> ChunkPredicate | None:
        """What a group's search is kept to: None when no tag was asked."""
        from kennis.engine.annotations import (
            ANNOTATIONS_FILENAME,
            AnnotationStore,
            admitting,
        )

        if not self.names:
            return None
        return admitting(
            self.stores.get(root / ANNOTATIONS_FILENAME, AnnotationStore()),
            self.names,
            index.chunks,
        )

    def marked(self, root: Path, index: LoadedIndex) -> dict[str, tuple[Span, ...]]:
        """Where, in each chunk, the words the asked tags are on: what a
        passage this filter admitted shows (#50, unit 3b). Empty when no
        tag was asked."""
        from kennis.engine.annotations import (
            ANNOTATIONS_FILENAME,
            AnnotationStore,
            annotated_spans,
        )

        if not self.names:
            return {}
        return annotated_spans(
            self.stores.get(root / ANNOTATIONS_FILENAME, AnnotationStore()),
            self.names,
            index.chunks,
        )


def _with_owners(
    context: Context, filters: list[Filter] | None, owners: Sequence[str]
) -> list[Filter] | None:
    """`filters` and, when owners are asked for, the predicate that keeps
    what they own (boepie's issue, 2026-12-09).

    By owner and not by folder: a pack's notes are filed under
    `notes/<pack id>/`, but a folder misses its top-level note and takes in
    a note of the user's filed under the same name.
    """
    from kennis.engine.errors import InputError
    from kennis.holdings import owners_held

    asked = tuple(dict.fromkeys(owners))
    if not asked:
        return filters
    known = {"user"} | {
        owner for counted in owners_held(context).values() for owner in counted
    }
    unknown = [owner for owner in asked if owner not in known]
    if unknown:
        named = ", ".join(sorted(known, key=lambda owner: (owner != "user", owner)))
        raise InputError(
            f"no document is owned by {', '.join(repr(one) for one in unknown)}: "
            f"an owner is 'user' or 'pack:<id>', and the owners here are {named}",
            resolution="kennis pack list",
        )
    owned = Filter(field="owner", op="in", value=list(asked), absent="user")
    return [*(filters or []), owned]


def _tags_asked(
    context: Context, tags: Sequence[str], bundles: Sequence[Path | None]
) -> _Tagged:
    from kennis.engine.annotations import ANNOTATIONS_FILENAME, read_annotations
    from kennis.engine.errors import KennisError
    from kennis.engine.tags import tag_name

    names = tuple(dict.fromkeys(tag_name(tag) for tag in tags))
    if not names:
        return _Tagged((), {})
    roots = [context.corpus_root, *(bundle for bundle in bundles if bundle is not None)]
    stores = {
        root / ANNOTATIONS_FILENAME: read_annotations(root / ANNOTATIONS_FILENAME)
        for root in roots
    }
    held = {name for store in stores.values() for name in store.tag_names()}
    for name in names:
        if name not in held:
            raise KennisError(f"nothing is tagged {name}", resolution="kennis tags")
    return _Tagged(names, stores)


def _hits_in(
    context: Context,
    index: LoadedIndex,
    name: str,
    question: str,
    *,
    wanted: int,
    filters: list[Filter] | None,
    mode: str | None,
    choice: VersionChoice,
    rebuild: str,
    within: ChunkPredicate | None = None,
    marked: Mapping[str, tuple[Span, ...]] | None = None,
) -> _Searched:
    """One group's hits, whether it ran lexically although more was asked
    of it, and what it says about its model.

    `rebuild` is the command that builds this group's index again, named
    when the index's model is not the configured one.

    **An index is searched with the model it was built with**, reached at
    that backend's address (`address_for`), because a question embedded by
    any other model is compared with vectors it did not make. When that
    model cannot embed the question at all - unreachable, or refused - the
    group is matched by keywords and says why, and the others are searched
    as usual: one scope's model was failing the whole sweep (issue #16).
    """
    from kennis.engine.errors import EmbeddingUnavailable
    from kennis.engine.rag.embedding import address_for
    from kennis.engine.rag.search import search

    # Per group, not once for the sweep. A bundle's method is its own
    # setting with its own default, because a dense bundle index costs what
    # `retrieval.context_method` exists to avoid. An explicit mode
    # overrides both.
    asked = mode or (
        context.settings.retrieval.context_method
        if is_bundle_group(name)
        else context.settings.retrieval.corpus_method
    )
    running = _runnable(index, asked)
    model = index.binding.model.model if index.binding.model else None
    # Enough candidates that merging equal passages across versions
    # still leaves `wanted`: asked for three over two versions, the
    # unchanged passage came twice, merged to one, and the changed
    # passage that ranked fourth - the one a reader comparing versions
    # wants - went unshown.
    breadth = choice.breadth if name == "docs" else 1
    # The address, from the configuration in force now. It is not in the
    # stored binding, because it is not part of what the vectors are.
    # Concern #210.
    host = address_for(
        index.binding.model.kind if index.binding.model else "",
        context.settings.embedding,
    )
    # The docs scope alone: a notes group may be called `pydantic/2.12` as
    # well.
    narrowed = _with_versions(filters, choice.left_out) if name == "docs" else filters
    unembedded: Unembedded | None = None
    try:
        results = search(
            index,
            question,
            top_k=wanted * breadth,
            filters=narrowed,
            mode=running,
            host=host,
            within=within,
        )
    except (EmbeddingUnavailable, SettingsError) as refused:
        # Only a mode that embeds the question can get here, so keywords
        # alone are a search this index can still run.
        if running == "bm25":
            raise
        _LOG.warning(
            "the %s model could not embed the question, so %s was matched by "
            "keywords only: %s",
            index.binding.model.kind if index.binding.model else "",
            name,
            refused,
        )
        unembedded = Unembedded(name, str(refused), refused.resolution)
        results = search(
            index,
            question,
            top_k=wanted * breadth,
            filters=narrowed,
            mode="bm25",
            within=within,
        )
    # A passage a tag admitted carries the words the tag is on (#50).
    words = marked or {}
    found = [
        Hit(
            collection=name,
            result=result,
            model=model,
            annotated=tuple(
                (span.start, span.end) for span in words.get(result.chunk.id, ())
            ),
        )
        for result in results
    ]
    if unembedded is None:
        found = with_unrelated_reference(found, index, host=host)
    if name == "docs":
        found = merged_across_versions(found)[:wanted]
    # `top_k` per group, not across them: each group is a complete answer
    # from its source rather than a truncated share of a blend.
    return _Searched(
        hits=found,
        fell_back=running != asked and asked != "bm25",
        other_model=_other_model(index, name, context, rebuild),
        unembedded=unembedded,
    )


def _other_model(
    index: LoadedIndex, name: str, context: Context, rebuild: str
) -> OtherModel | None:
    """The index's model when it is not the configured one, or None.

    Nothing to say for an index with no model (that is `degraded`'s case)
    or a configuration that names none: building again with no model would
    remove the index's meaning, which nobody asked for.
    """
    built = index.binding.model
    configured = context.settings.embedding
    if built is None or configured.backend == "none":
        return None
    if (built.kind, built.model) == (configured.backend, configured.model):
        return None
    return OtherModel(
        name=name,
        built_backend=built.kind,
        built_model=built.model,
        configured_backend=configured.backend,
        configured_model=configured.model,
        resolution=rebuild,
    )


def with_unrelated_reference(
    hits: list[Hit], index: LoadedIndex, *, host: str | None
) -> list[Hit]:
    """The hits, each carrying the collection's unrelated reference when
    the meaning leg scored them on a model with no measured cuts (#599).

    A failure to embed the anchor questions leaves the hits as they were:
    the search already succeeded, and its meaning level is what is lost.
    """
    from kennis.engine.rag.anchors import unrelated_reference
    from kennis.render.hits import CALIBRATED_MODELS

    model = index.binding.model
    if model is None or model.model in CALIBRATED_MODELS:
        return hits
    if not any(hit.result.dense_score is not None for hit in hits):
        return hits
    try:
        reference = unrelated_reference(index, host=host)
    except KennisError:
        return hits
    if reference is None:
        return hits
    return [replace(hit, unrelated=reference) for hit in hits]


@dataclass(frozen=True, slots=True)
class VersionChoice:
    """What a docs search leaves out, and how many versions of one page
    it may find at most - which is how many candidates it takes to still
    fill the count once equal passages are merged."""

    left_out: tuple[str, ...]
    breadth: int


# What every scope but docs searches: no version is left out.
_NO_VERSIONS: Final = VersionChoice(left_out=(), breadth=1)


def versions_left_out(context: Context, versions: Sequence[str]) -> VersionChoice:
    """The docs `project/version` groups a search leaves out, by the
    reader's choice; see `excluded_versions`."""
    held = project_versions(Collection(root=context.corpus_root, name="docs").path)
    left_out = excluded_versions(held, versions)
    searched = [
        sum(
            1
            for version in held_versions.held
            if f"{project}/{version}" not in left_out
        )
        for project, held_versions in held.items()
    ]
    return VersionChoice(left_out=left_out, breadth=max([1, *searched]))


def _with_versions(
    filters: list[Filter] | None, left_out: tuple[str, ...]
) -> list[Filter] | None:
    if not left_out:
        return filters
    return [*(filters or []), Filter(field="group", op="not_in", value=list(left_out))]


def merged_across_versions(hits: list[Hit]) -> list[Hit]:
    """One hit for a passage that is word for word the same in several
    versions of one page, labelled with each (#489).

    Exact equality and nothing looser: a passage that differs by a word is
    shown in each version, because the difference is what a reader
    searching two versions is looking for. The first, best-ranked copy
    stands for the rest.
    """
    kept: list[Hit] = []
    first_of: dict[tuple[str, str, str], int] = {}
    for hit in hits:
        docs = hit.result.chunk.metadata.get("docs")
        version = docs.get("version") if isinstance(docs, dict) else None
        if not isinstance(docs, dict) or not isinstance(version, str):
            kept.append(hit)
            continue
        key = (str(docs.get("project")), str(docs.get("page")), hit.result.chunk.text)
        if key not in first_of:
            first_of[key] = len(kept)
            kept.append(hit)
            continue
        position = first_of[key]
        earlier = kept[position]
        kept[position] = replace(
            earlier, merged_versions=(*earlier.merged_versions, version)
        )
    return kept


def _runnable(index: LoadedIndex, asked: str) -> Mode:
    """The mode this index can actually run.

    Refusing would be wrong: a fresh install may have no embedding
    backend at all, and requiring `--mode bm25` on every search is a
    flag people alias away. A silent downgrade would be worse - it
    would have them comparing result quality against a dense index
    they do not have, which is why the caller is told through
    `Sweep.degraded`.
    """
    if index.matrix is not None or asked == "bm25":
        return as_mode(asked)
    return "bm25"


# `Mode` is a PEP 695 alias, and **`get_args(Mode)` returns `()`** for
# one - the members are behind `__value__`. Read wrongly, the check
# below rejects every mode there is and names none of them in the
# refusal, which is how this arrived. Concern #339.
_MODES: Final[tuple[str, ...]] = get_args(Mode.__value__)


def as_mode(asked: str) -> Mode:
    """`asked` as the engine's own type.

    A cast in effect, and narrow on purpose: the command line builds
    its `Choice` from the same members, so the only way here with
    anything else is a settings file, which pydantic has already
    validated against the same three values.
    """
    if asked not in _MODES:
        raise SettingsError(
            f"'{asked}' is not a search mode; use one of {', '.join(_MODES)}",
            resolution="kennis config get retrieval.corpus_method",
        )
    return cast(Mode, asked)


def _load(
    context: Context, name: str, *, bundle: Path | None, named: bool
) -> LoadedIndex | None:
    """One scope's index, or None when there is none and that is allowed.

    A missing index is fatal for a scope the user named and ordinary
    for one they did not. Anything else - an unreadable index, a
    binding that cannot be parsed - propagates either way, because
    silently dropping a scope the user believes was searched is the
    same failure as answering "no hits" for one that was never built.

    For context there are two ways to have nothing: no bundle governs
    this directory at all, and a bundle that has never been indexed.
    Both are absences of the same kind here, and they carry different
    resolutions, which is why each raises its own error.
    """
    from kennis.engine.context.index import load_bundle_index
    from kennis.held_indexes import corpus_index

    try:
        if name == CONTEXT_COLLECTION:
            if bundle is None:
                raise ContextNotFound
            return load_bundle_index(bundle)
        return corpus_index(context, name)
    except (NothingToIndex, ContextNotFound):
        if not named:
            return None
        if (
            name != CONTEXT_COLLECTION
            and not Collection(root=context.corpus_root, name=name).contents().documents
        ):
            # An index is not the way out of an empty collection: `corpus
            # index` answers only that there is nothing to index (trial
            # 6.9, #726).
            raise NothingToIndex(
                f"the {name} collection holds no documents, so there is "
                "nothing in it to search",
                resolution="kennis corpus add --help",
            ) from None
        raise


def _why_skipped(
    name: str, *, context: Context, corpus_exists: bool, bundle: Path | None
) -> Skipped | None:
    """Why this scope was not searched, or None when it is not worth saying.

    Two kinds of absence, and only one of them is news.

    **A store that exists and has not been indexed is reported**,
    because the reader has one and may well believe it was searched -
    which is the failure this whole check exists to prevent.

    **A store that does not exist, or holds nothing, is not.** Most
    searches run outside any project, so warning that there is no
    bundle here would put a line about a feature the reader is not
    using above every answer; a machine with no corpus is told so by
    the refusal when nothing at all could be searched; and an empty
    collection is skipped by `kennis corpus index` itself, so naming
    that command would leave the same warning on the next search.
    Nobody believes a store they have never filled was searched.
    """
    from kennis.engine.context.notes import indexed_documents

    if name == CONTEXT_COLLECTION:
        # A bundle with nothing to index yet holds nothing an index would
        # add.
        if bundle is None or not indexed_documents(bundle):
            return None
        return Skipped(name, "kennis context index")
    if not corpus_exists:
        return None
    if not Collection(root=context.corpus_root, name=name).contents().documents:
        return None
    return Skipped(name, f"kennis corpus index --collection {name}")


def nothing_to_search(
    skipped: Sequence[Skipped], *, corpus_exists: bool
) -> NothingToIndex:
    """The refusal when no scope could be searched, naming a real command.

    **The first skipped scope's own command**, and `skipped` is in
    `SCOPE_NAMES` order, so a project with an unindexed bundle is told
    `kennis context index` rather than something about the corpus.
    That is the ordinary state of a fresh clone - the bundle's index
    is gitignored (#248), so the documents arrive and the index does
    not - which makes it the first thing many readers will ever see.

    An empty `skipped` means nothing exists to index: every scope was
    dropped for not being there at all, which `_why_skipped` reports
    as None. Then the command is the one that creates something.
    """
    if skipped:
        return NothingToIndex(
            "nothing that could be searched has an index yet",
            resolution=skipped[0].resolution,
        )
    if not corpus_exists:
        # `kennis corpus index` would fail with "no corpus found",
        # which is a second error to read rather than an answer.
        return NothingToIndex(
            "there is nothing to search: no corpus on this machine, and no "
            "context bundle in this directory",
            resolution="kennis corpus init",
        )
    return NothingToIndex(
        "there is nothing to search: the corpus is empty",
        resolution="kennis corpus add --help",
    )


__all__ = [
    "MAX_TOP_K",
    "OtherModel",
    "Skipped",
    "Sweep",
    "Unembedded",
    "as_mode",
    "chunk_range",
    "context_for",
    "document_chunks",
    "index_for",
    "mode_for",
    "nothing_to_search",
    "search_scope",
    "sweep",
]
