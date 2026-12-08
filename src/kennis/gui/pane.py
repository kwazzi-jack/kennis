"""What the left pane shows: the collections, and every project's bundle.

**Rows on every page, documents on request.** Every page draws the
collections with their counts and states - one `holdings` call, about
50 ms on a corpus of 56 documents - but not the documents inside them.
Measured, drawing every document costs about 0.7 ms each, which is most
of a second at a thousand; so a collection's documents are fetched from
`/tree/{collection}` when the reader opens it.

**Four states, not two.** An empty collection has nothing to index and
one never indexed is not stale; both differ from an index that is
merely behind. `Holding.is_current` answers "is there anything to do",
which is what a dot beside a name is for (#245).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from starlette.requests import Request

from kennis.context import existing_corpus
from kennis.engine.context.notes import bundle_documents
from kennis.engine.context.projects import known_projects
from kennis.engine.errors import KennisError, ProjectListUnreadable
from kennis.engine.history.history import HistoryEntry
from kennis.gui.tagged import ShownTag, pane_tags
from kennis.holdings import Holding, holdings, installed_pack_count, last_change

type PaneState = Literal["empty", "none", "behind", "current"]


@dataclass(frozen=True, slots=True)
class PaneCollection:
    """One collection's row.

    `waiting` is how many of its documents a search cannot find yet:
    every document when it has never been indexed, otherwise those added
    or changed since. A document gone since does not wait for anything.
    """

    collection: str
    documents: int
    state: PaneState
    waiting: int = 0


@dataclass(frozen=True, slots=True)
class Pane:
    """Everything the pane draws on every page.

    `readable` is False when the corpus could not be read at all. The
    pane then says so in place of its rows rather than failing the page
    around it: a reader who opened the window to fix exactly that needs
    the rest of the window.

    `last_change` is the corpus's newest commit, which the strip reads
    too, so a page asks git for it once.
    """

    collections: tuple[PaneCollection, ...]
    # Every project whose bundle is where the list says, by name: the
    # window belongs to no one project (14g, #512).
    projects: tuple[str, ...]
    readable: bool = True
    # Every listed project whose bundle is not there, so it can be forgotten
    # from the window; never offered to search or to write into.
    missing: tuple[str, ...] = ()
    packs: int = 0
    last_change: HistoryEntry | None = None
    # Each tag and how much it holds, the corpus's and every project's (#625).
    tags: tuple[ShownTag, ...] = ()

    @property
    def documents(self) -> int:
        """Every document the corpus holds."""
        return sum(row.documents for row in self.collections)

    @property
    def waiting(self) -> int:
        """Every document a search cannot find yet."""
        return sum(row.waiting for row in self.collections)


@dataclass(frozen=True, slots=True)
class BundleFolder:
    """One directory of the bundle and the documents directly in it.

    `name` is empty for the bundle's own top level.
    """

    name: str
    documents: tuple[str, ...]


def state_of(holding: Holding) -> PaneState:
    """Which of the four states a collection is in."""
    if holding.documents == 0:
        return "empty"
    if holding.freshness is None:
        return "none"
    return "current" if holding.is_current else "behind"


def waiting_in(holding: Holding) -> int:
    """How many of a collection's documents a search cannot find yet."""
    if holding.freshness is None:
        return holding.documents
    return holding.freshness.added + holding.freshness.changed


def pane_now(request: Request) -> Pane:
    """The pane as it is at this request, computed once for it: the frame
    and a page's own body both ask (#749)."""
    drawn = getattr(request.state, "pane", None)
    if isinstance(drawn, Pane):
        return drawn
    pane = _pane_of(request)
    request.state.pane = pane
    return pane


def _pane_of(request: Request) -> Pane:
    del request
    projects = present_projects()
    missing = missing_projects()
    try:
        context = existing_corpus()
        held = holdings(context)
        packs = installed_pack_count(context)
        newest = last_change(context)
    except KennisError:
        return Pane(collections=(), projects=projects, readable=False, missing=missing)
    return Pane(
        collections=tuple(
            PaneCollection(
                collection=holding.collection,
                documents=holding.documents,
                state=state_of(holding),
                waiting=waiting_in(holding),
            )
            for holding in held
        ),
        projects=projects,
        missing=missing,
        packs=packs,
        last_change=newest,
        tags=pane_tags(context),
    )


def present_projects() -> tuple[str, ...]:
    """The name of every known project whose bundle is where the list says.

    A list that cannot be read lists none rather than failing the page,
    for the reason `Pane.readable` gives; `kennis context list` says why.
    """
    try:
        return tuple(project.name for project in known_projects() if project.present)
    except ProjectListUnreadable:
        return ()


def missing_projects() -> tuple[str, ...]:
    """The name of every known project whose bundle is not where the list
    says: a folder moved, deleted or on a disk not mounted."""
    try:
        return tuple(
            project.name for project in known_projects() if not project.present
        )
    except ProjectListUnreadable:
        return ()


def bundle_folders(bundle: Path) -> list[BundleFolder]:
    """The bundle's documents by directory, top level first.

    Paths are relative to the bundle and written with forward slashes,
    because they become `/bundle/{path}` addresses.
    """
    grouped: dict[str, list[str]] = {}
    for path in bundle_documents(bundle):
        relative = path.relative_to(bundle).as_posix()
        folder, _, _ = relative.rpartition("/")
        grouped.setdefault(folder, []).append(relative)
    return [
        BundleFolder(name=folder, documents=tuple(sorted(documents)))
        for folder, documents in sorted(
            grouped.items(), key=lambda pair: (pair[0] != "", pair[0])
        )
    ]


__all__ = [
    "BundleFolder",
    "Pane",
    "PaneCollection",
    "PaneState",
    "bundle_folders",
    "missing_projects",
    "pane_now",
    "present_projects",
    "state_of",
    "waiting_in",
]
