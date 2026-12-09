"""`list_corpus`: what is held, rather than what matches a query.

The tool an agent calls before filtering a search - which docs projects
exist, whether a paper is present at all - and the only one that answers
without an index, because it walks the collections directly.

**Counts by default, handles on request.** A corpus of several hundred
documents listed in full is most of a context window spent on something
the caller did not ask for, so `detail="summary"` answers with the shape
and `detail="documents"` answers with the rows.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from kennis.client import api
from kennis.context import existing_corpus
from kennis.engine.context.bundle import find_bundle
from kennis.engine.corpus.layout import place_in_corpus
from kennis.engine.corpus.schema import COLLECTION_NAMES
from kennis.render.packs import (
    MISSING_PAPERS_REMEDY,
    describe_missing_paper,
    describe_missing_papers,
)
from kennis.render.words import describe_held_versions

type Detail = Literal["summary", "documents"]


def list_corpus(collection: str | None = None, detail: Detail = "summary") -> str:
    """What the corpus holds, by collection.

    Call this to learn what exists before searching for it: which docs
    projects are present, whether a paper was ever added, how much is in
    each collection. It needs no index, so it answers on a corpus that
    has never been indexed.

    `collection` narrows to one of `notes`, `literature` or `docs`.
    `detail="documents"` adds a row per document with the `document_id`
    `read` takes - copy one from here, never construct it.

    Each collection a pack owns documents in names those packs, as the
    `pack:<id>` that `search`'s `owners` takes.

    With no `collection`, the tags in use and the installed packs follow.
    The `context` bundle is not listed: it lives in the project's
    repository and its files are read with native file tools.
    """
    corpus_root = existing_corpus().corpus_root
    wanted = [collection] if collection else list(COLLECTION_NAMES)
    unknown = [name for name in wanted if name not in COLLECTION_NAMES]
    if unknown:
        # Named rather than silently empty: an agent that mistyped a
        # collection and got "0 documents" would conclude the corpus is
        # empty rather than that it asked the wrong question.
        return (
            f"no collection called '{unknown[0]}'. "
            f"The collections are {', '.join(COLLECTION_NAMES)}."
        )

    lines: list[str] = []
    owners = api.owners_held(corpus_root)
    for name in wanted:
        contents = api.contents(corpus_root, name)
        held = contents.documents
        lines.append(f"{name}: {len(held)} document{'' if len(held) == 1 else 's'}")
        lines.extend(_owned_by_packs(owners.get(name, {})))
        if name == "docs":
            # What `search` may be told to search in docs, as `kennis corpus
            # version` says it: a line per project, not per page.
            lines.extend(
                f"  {project}: {describe_held_versions(versions)}"
                for project, versions in api.docs_versions(corpus_root).items()
            )
        if detail == "documents":
            lines.extend(
                f"  {document.id}  {place_in_corpus(document.md_path, corpus_root)}"
                for document in held
            )
        if name == "literature":
            lines.extend(_missing_pack_papers(corpus_root))
        if contents.unreadable:
            # The other half of `contents`, which exists so a caller
            # cannot take the documents without seeing it. An agent told
            # a collection holds twelve when it holds thirteen, one of
            # them broken, has been told something false.
            lines.append(
                f"  ({len(contents.unreadable)} could not be read; "
                f"run `kennis corpus status`)"
            )
    if collection is None:
        lines.extend(_tags_in_use(corpus_root))
        lines.extend(_installed_packs(corpus_root))
    return "\n".join(lines)


def _owned_by_packs(owners: dict[str, int]) -> list[str]:
    """The packs that own documents in one collection, each by the
    `owners` value `search` takes, so an agent knows what it can keep a
    search to (boepie's issue, 2026-12-09); none when the user owns all."""
    packs = {owner: count for owner, count in owners.items() if owner != "user"}
    if not packs:
        return []
    named = ", ".join(f"{owner} ({count})" for owner, count in packs.items())
    return [f"  owned by packs: {named}; the rest are the user's own"]


def _installed_packs(corpus_root: Path) -> list[str]:
    """A line per installed pack, in `kennis pack list`'s words and order
    (#724). Only for the whole corpus: a pack declares into several
    collections, so it belongs to none of them."""
    from kennis.render.packs import describe_installed

    listing = api.pack_listing(corpus_root)
    if not listing.packs:
        return []
    ordered = sorted(listing.packs, key=lambda one: one.state.pack_id)
    return [
        "packs:",
        *(f"  {one.state.pack_id}: {describe_installed(one)}" for one in ordered),
    ]


def _missing_pack_papers(corpus_root: Path) -> list[str]:
    """The papers a pack declares and the corpus lacks (Brian, 2026-11-27),
    so an agent asked whether a paper is held learns that a pack expects it
    and that `kennis corpus sync` would bring it, rather than only "no"."""
    missing = api.missing_pack_papers(corpus_root)
    if not missing:
        return []
    return [
        f"  {describe_missing_papers(len(missing))}; {MISSING_PAPERS_REMEDY} "
        "(`kennis corpus sync`):",
        *(f"    {describe_missing_paper(paper)}" for paper in missing),
    ]


def _tags_in_use(corpus_root: Path) -> list[str]:
    """One line naming each tag and how much it holds, the corpus's and
    this project's (#625), for `tags=` on a search; none when nothing is
    tagged."""
    listed = api.tags(corpus_root, find_bundle(Path.cwd()))
    if not listed:
        return []
    named = ", ".join(f"{one.name} ({len(one.targets)})" for one in listed)
    return [f"tags: {named}"]


__all__ = ["list_corpus"]
