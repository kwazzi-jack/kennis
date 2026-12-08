"""How long the service keeps a collection's index in memory between
searches: `retrieval.index_memory` (Brian, 2026-12-03, GitHub #9).

Reading an index is most of a search's time on a real corpus: 0.6 s for
Brian's 12380 literature chunks, nearly all of it parsing the chunks'
text, while the vectors take 11 ms; holding his three indexes was 265 MB
(#747). So what is kept is the whole `LoadedIndex`, and the three modes
trade that time against that memory:

- ``adaptive``: kept from a collection's first search until
  `retrieval.adaptive_minutes` pass without one, then freed by a timer;
- ``performance``: kept until the service stops, and the default
  collections read ahead when it starts (`preload`);
- ``efficient``: read for each search and dropped, as kennis always did.

A held index is shared by searches running at once, so nothing may change
one; the search code only reads it. It is read again when a build has
replaced it: the signature below is what a build changes. Beside
`retrieval.py`, because every front end's search runs here, in the
service.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
import weakref
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    from kennis.context import Context
    from kennis.engine.rag.index import LoadedIndex
    from kennis.engine.settings import Settings

_LOG: Final = logging.getLogger(__name__)

type IndexMemory = Literal["adaptive", "performance", "efficient"]
type Loader = Callable[[Path, str], "LoadedIndex"]
# What a build changes: the directory it swaps in (a new inode, a new
# mtime) and the files it writes. Read with a few `stat`s per search, which
# is microseconds against the read it saves. A file edited in place - only
# a test does that - changes its own mtime and size.
type Signature = tuple[tuple[int, int, int], ...]
_SIGNED: Final = ("manifest.json", "binding.json", "chunks.jsonl")


def return_freed_memory() -> None:
    """Ask the C library to return memory it holds free to the system.

    A freed index's memory stays with glibc's heap for reuse, not with the
    system: measured, 191 MB of two freed indexes stayed resident while
    Python held 1 MB of it, and `malloc_trim` returned 136 MB in 8 ms
    (#747). Linux's glibc only; elsewhere, or where the C library has no
    `malloc_trim` (musl), nothing is asked.
    """
    if sys.platform.startswith("linux"):
        try:
            trim = ctypes.CDLL(None).malloc_trim
        except (OSError, AttributeError):
            return
        trim(0)


def _load(root: Path, collection: str) -> LoadedIndex:
    """`load_index`, looked up when called, so a test that replaces it
    counts what the process's own store reads."""
    from kennis.engine.rag import index

    return index.load_index(root, collection)


@dataclass(slots=True)
class _Held:
    index: LoadedIndex
    signature: Signature
    mode: IndexMemory
    idle_seconds: float
    last_used: float


@dataclass(slots=True)
class HeldIndexes:
    """The indexes this process keeps, keyed by collection directory."""

    loader: Loader = _load
    clock: Callable[[], float] = time.monotonic
    # Called with a collection's directory after its index was freed: for
    # a test to wait on the event rather than on a time.
    on_release: Callable[[Path], None] | None = None
    # Asked once an index is gone, so the memory leaves the process.
    give_back: Callable[[], None] = return_freed_memory
    _held: dict[Path, _Held] = field(default_factory=dict)
    _loading: dict[Path, threading.Lock] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _timer: threading.Timer | None = None

    def index(
        self,
        index_root: Path,
        collection: str,
        *,
        mode: IndexMemory,
        idle_seconds: float,
    ) -> LoadedIndex:
        """The collection's published index, from memory when the mode
        keeps it and its build is the one held."""
        where = index_root / collection
        if mode == "efficient":
            self._forget(where)
            unkept = self.loader(index_root, collection)
            # Given back once the search has dropped it, which only the
            # index's own end says.
            weakref.finalize(unkept, self.give_back)
            return unkept
        with self._load_lock(where):
            signature = _signature_of(index_root, collection)
            with self._lock:
                held = self._held.get(where)
                if held is not None and held.signature == signature:
                    held.mode = mode
                    held.idle_seconds = idle_seconds
                    held.last_used = self.clock()
                    loaded = held.index
                else:
                    loaded = None
            if loaded is None:
                loaded = self.loader(index_root, collection)
                with self._lock:
                    self._held[where] = _Held(
                        index=loaded,
                        signature=signature,
                        mode=mode,
                        idle_seconds=idle_seconds,
                        last_used=self.clock(),
                    )
        self._arm()
        return loaded

    def preload(self, index_root: Path, collections: Iterable[str]) -> None:
        """Read ahead each named collection that has an index, to be kept
        as performance keeps one. One that cannot be read is left for its
        first search, which says why."""
        from kennis.engine.errors import KennisError

        for collection in collections:
            if not (index_root / collection / "latest.json").is_file():
                continue
            try:
                self.index(index_root, collection, mode="performance", idle_seconds=0)
            except (KennisError, OSError, ValueError) as error:
                _LOG.warning(
                    "could not read the %s index ahead of its first search: %s",
                    collection,
                    error,
                )

    def held(self) -> frozenset[Path]:
        """The collection directories whose index is held."""
        with self._lock:
            return frozenset(self._held)

    def release_idle(self) -> None:
        """Free every adaptive index left unsearched for its minutes, and
        arm the timer for the next."""
        now = self.clock()
        with self._lock:
            idle = [
                where
                for where, held in self._held.items()
                if held.mode == "adaptive" and now - held.last_used >= held.idle_seconds
            ]
            for where in idle:
                del self._held[where]
        if idle:
            self.give_back()
        for where in idle:
            _LOG.info("freed the index of %s after its idle minutes", where.name)
            if self.on_release is not None:
                self.on_release(where)
        self._arm()

    def clear(self) -> None:
        """Hold nothing, and stop the timer."""
        with self._lock:
            self._held.clear()
            timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()

    def _forget(self, where: Path) -> None:
        with self._lock:
            forgotten = self._held.pop(where, None)
        if forgotten is None:
            return
        del forgotten
        self.give_back()
        if self.on_release is not None:
            self.on_release(where)

    def _load_lock(self, where: Path) -> threading.Lock:
        with self._lock:
            return self._loading.setdefault(where, threading.Lock())

    def _arm(self) -> None:
        """One timer, for the earliest an adaptive index may be freed; none
        while nothing adaptive is held. Re-armed, never periodic."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            expiries = [
                held.last_used + held.idle_seconds
                for held in self._held.values()
                if held.mode == "adaptive"
            ]
            if not expiries:
                return
            delay = max(0.0, min(expiries) - self.clock())
            timer = threading.Timer(delay, self.release_idle)
            timer.daemon = True
            timer.name = "kennis-index-release"
            self._timer = timer
        timer.start()


def _signature_of(index_root: Path, collection: str) -> Signature:
    from kennis.engine.rag.index import published_directory

    directory = published_directory(index_root, collection)
    signed = [os.stat(directory)]
    signed.extend(
        os.stat(directory / name) for name in _SIGNED if (directory / name).exists()
    )
    return tuple((each.st_ino, each.st_mtime_ns, each.st_size) for each in signed)


# The process's own: the service's, since every search runs there.
HELD: Final = HeldIndexes()


def corpus_index(context: Context, collection: str) -> LoadedIndex:
    """A corpus collection's index, kept as `retrieval.index_memory` says.

    Every reader of a corpus index goes through here - a search, a sweep,
    a passage read and a citation of a chunk - so a mode is honoured by
    all of them, and none reads an index another has just read. Raises
    `NothingToIndex` for a collection with none, as `load_index` does.
    """
    from kennis.engine.corpus.layout import index_root

    retrieval = context.settings.retrieval
    return HELD.index(
        index_root(context.corpus_root),
        collection,
        mode=retrieval.index_memory,
        idle_seconds=retrieval.adaptive_minutes * 60,
    )


def read_ahead(
    corpus_root: Path, settings: Settings, *, store: HeldIndexes = HELD
) -> threading.Thread | None:
    """With `retrieval.index_memory` performance, read the default
    collections' indexes in the background, so the first search does not
    wait for them; None otherwise. Started by the service once it listens,
    so a slow read never delays the service's start."""
    from kennis.engine.corpus.layout import index_root
    from kennis.engine.corpus.schema import COLLECTION_NAMES
    from kennis.engine.settings import default_scopes

    if settings.retrieval.index_memory != "performance":
        return None
    collections = [
        name
        for name in default_scopes(settings.retrieval.default_collections)
        if name in COLLECTION_NAMES
    ]
    reader = threading.Thread(
        target=store.preload,
        args=(index_root(corpus_root), collections),
        daemon=True,
        name="kennis-index-read-ahead",
    )
    reader.start()
    return reader


__all__ = [
    "HELD",
    "HeldIndexes",
    "IndexMemory",
    "corpus_index",
    "read_ahead",
    "return_freed_memory",
]
