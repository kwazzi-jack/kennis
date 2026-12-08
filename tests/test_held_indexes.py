"""How long a search keeps an index in memory: `retrieval.index_memory`
(Brian, 2026-12-03, GitHub #9; sketch `2026-12-03-index-memory-modes`).

adaptive keeps a collection's index from its first search until
`retrieval.adaptive_minutes` pass without one; performance keeps the
default collections' from the service's start until it stops; efficient
reads it for each search, as kennis always had. A held index is read
again when a build replaces it. Reading an index is most of a search's
time on a real corpus (~0.6 s for 12380 chunks, #747), so "read once"
is the property, counted here by the loader's calls.
"""

from __future__ import annotations

import gc
import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import CliRunner

from kennis.cli.__main__ import main
from kennis.engine.rag import index as index_module
from kennis.engine.rag.index import LoadedIndex, load_index
from kennis.engine.setting_costs import costs_of
from kennis.engine.settings import Settings
from kennis.engine.setup import every_question
from kennis.held_indexes import HeldIndexes, read_ahead, return_freed_memory

# Written by hand (#373): Brian's defaults.
DEFAULT_MODE = "adaptive"
DEFAULT_MINUTES = 5
_WAIT_SECONDS = 10


@pytest.fixture
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A corpus whose notes are indexed; docs is left unindexed."""
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    run = CliRunner()
    assert run.invoke(main, ["corpus", "init"]).exit_code == 0
    a_note(tmp_path, "gains", "Gain calibration solves for antenna gains.")
    assert run.invoke(main, ["corpus", "index", "--collection", "notes"]).exit_code == 0
    return tmp_path / "corpus"


def a_note(tmp_path: Path, name: str, body: str) -> None:
    source = tmp_path / "sources" / f"{name}.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(f"# {name}\n\n{body}\n", encoding="utf-8")
    assert CliRunner().invoke(main, ["corpus", "add", "-n", str(source)]).exit_code == 0


def index_root(corpus: Path) -> Path:
    return corpus / "index"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class CountingLoader:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, root: Path, collection: str) -> LoadedIndex:
        self.calls.append(collection)
        return load_index(root, collection)


class GivenBack:
    """Counts the store's requests to return freed memory to the system."""

    def __init__(self) -> None:
        self.times = 0

    def __call__(self) -> None:
        self.times += 1


def a_store(
    clock: Clock | None = None,
    on_release: Callable[[Path], None] | None = None,
    give_back: GivenBack | None = None,
) -> tuple[HeldIndexes, CountingLoader]:
    loader = CountingLoader()
    store = HeldIndexes(
        loader=loader,
        clock=clock or Clock(),
        on_release=on_release,
        give_back=give_back or GivenBack(),
    )
    return store, loader


def test_efficient_reads_for_every_search_and_keeps_nothing(corpus: Path) -> None:
    store, loader = a_store()
    for _ in range(3):
        store.index(index_root(corpus), "notes", mode="efficient", idle_seconds=300)

    assert loader.calls == ["notes"] * 3
    assert store.held() == frozenset()


def test_adaptive_reads_once_while_it_is_searched(corpus: Path) -> None:
    store, loader = a_store()
    first = store.index(index_root(corpus), "notes", mode="adaptive", idle_seconds=300)
    second = store.index(index_root(corpus), "notes", mode="adaptive", idle_seconds=300)

    assert loader.calls == ["notes"]
    assert second is first
    assert len(store.held()) == 1


def test_adaptive_frees_an_index_left_unsearched_for_its_minutes(corpus: Path) -> None:
    clock = Clock()
    store, loader = a_store(clock)
    store.index(index_root(corpus), "notes", mode="adaptive", idle_seconds=300)

    clock.now += 299
    store.release_idle()
    assert len(store.held()) == 1
    # A search restarts the count.
    store.index(index_root(corpus), "notes", mode="adaptive", idle_seconds=300)
    clock.now += 299
    store.release_idle()
    assert len(store.held()) == 1

    clock.now += 1
    store.release_idle()
    assert store.held() == frozenset()
    store.index(index_root(corpus), "notes", mode="adaptive", idle_seconds=300)
    assert loader.calls == ["notes", "notes"]


def test_adaptive_frees_by_itself_without_another_search(corpus: Path) -> None:
    """The real timer, released on the event it fires, never on a sleep
    (#533)."""
    released = threading.Event()
    store = HeldIndexes(loader=CountingLoader(), on_release=lambda _: released.set())
    store.index(index_root(corpus), "notes", mode="adaptive", idle_seconds=0.05)

    assert released.wait(_WAIT_SECONDS)
    assert store.held() == frozenset()


def test_performance_keeps_an_index_however_long_it_is_unsearched(
    corpus: Path,
) -> None:
    clock = Clock()
    store, loader = a_store(clock)
    store.index(index_root(corpus), "notes", mode="performance", idle_seconds=300)

    clock.now += 10 * 24 * 3600
    store.release_idle()
    assert len(store.held()) == 1
    store.index(index_root(corpus), "notes", mode="performance", idle_seconds=300)
    assert loader.calls == ["notes"]


def test_performance_reads_the_default_collections_ahead(corpus: Path) -> None:
    """Every one named that has an index; docs has none and is skipped."""
    store, loader = a_store()
    store.preload(index_root(corpus), ("docs", "notes"))

    assert loader.calls == ["notes"]
    store.index(index_root(corpus), "notes", mode="performance", idle_seconds=300)
    assert loader.calls == ["notes"]


@pytest.mark.parametrize(
    ("mode", "read"), [("performance", ["notes"]), ("adaptive", []), ("efficient", [])]
)
def test_the_service_reads_ahead_only_for_performance(
    corpus: Path, monkeypatch: pytest.MonkeyPatch, mode: str, read: list[str]
) -> None:
    """The default collections, in the background; literature and docs
    have no index here and are skipped."""
    monkeypatch.setenv("KENNIS_RETRIEVAL_INDEX_MEMORY", mode)
    from kennis.context import existing_corpus

    store, loader = a_store()
    reader = read_ahead(corpus, existing_corpus().settings, store=store)

    if reader is not None:
        reader.join(_WAIT_SECONDS)
        assert not reader.is_alive()
    assert loader.calls == read


def test_a_new_build_is_read_again(corpus: Path, tmp_path: Path) -> None:
    store, loader = a_store()
    before = store.index(index_root(corpus), "notes", mode="adaptive", idle_seconds=300)
    a_note(tmp_path, "phases", "Phase calibration follows the gains.")
    reindexed = CliRunner().invoke(main, ["corpus", "index", "--collection", "notes"])
    assert reindexed.exit_code == 0

    after = store.index(index_root(corpus), "notes", mode="adaptive", idle_seconds=300)

    assert loader.calls == ["notes", "notes"]
    assert len(after.chunks) > len(before.chunks)
    assert len(store.held()) == 1


def test_choosing_efficient_frees_what_was_held(corpus: Path) -> None:
    store, _ = a_store()
    store.index(index_root(corpus), "notes", mode="performance", idle_seconds=300)

    store.index(index_root(corpus), "notes", mode="efficient", idle_seconds=300)

    assert store.held() == frozenset()


def test_searches_arriving_together_read_the_index_once(corpus: Path) -> None:
    arrived = threading.Barrier(4)
    loader = CountingLoader()

    def slow(root: Path, collection: str) -> LoadedIndex:
        return loader(root, collection)

    store = HeldIndexes(loader=slow)
    found: list[LoadedIndex] = []

    def search() -> None:
        arrived.wait(_WAIT_SECONDS)
        found.append(
            store.index(index_root(corpus), "notes", mode="adaptive", idle_seconds=300)
        )

    threads = [threading.Thread(target=search) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(_WAIT_SECONDS)

    assert loader.calls == ["notes"]
    assert len(found) == 4
    assert all(each is found[0] for each in found)


@pytest.mark.parametrize(("mode", "reads"), [("adaptive", 1), ("efficient", 2)])
def test_two_searches_from_the_command_line_read_as_the_setting_says(
    corpus: Path, monkeypatch: pytest.MonkeyPatch, mode: str, reads: int
) -> None:
    monkeypatch.setenv("KENNIS_RETRIEVAL_INDEX_MEMORY", mode)
    calls: list[str] = []
    real = index_module.load_index

    def counted(root: Path, collection: str) -> LoadedIndex:
        if root == index_root(corpus):
            calls.append(collection)
        return real(root, collection)

    monkeypatch.setattr(index_module, "load_index", counted)
    run = CliRunner()
    for _ in range(2):
        result = run.invoke(main, ["search", "antenna gains", "--collection", "notes"])
        assert result.exit_code == 0, result.output

    assert calls.count("notes") == reads


def test_memory_is_given_back_once_an_efficient_search_drops_its_index(
    corpus: Path,
) -> None:
    """Freed memory stays with the C library until it is asked for it:
    measured, 191 MB of two freed indexes stayed resident and Python held
    1 MB of it (#747). So the store asks once the index is gone."""
    given = GivenBack()
    store, _ = a_store(give_back=given)
    found = store.index(index_root(corpus), "notes", mode="efficient", idle_seconds=300)
    assert given.times == 0

    del found
    gc.collect()

    assert given.times == 1


def test_memory_is_given_back_when_adaptive_frees(corpus: Path) -> None:
    clock = Clock()
    given = GivenBack()
    store, _ = a_store(clock, give_back=given)
    store.index(index_root(corpus), "notes", mode="adaptive", idle_seconds=300)
    store.release_idle()
    assert given.times == 0

    clock.now += 300
    store.release_idle()

    assert given.times == 1


def test_performance_gives_nothing_back(corpus: Path) -> None:
    clock = Clock()
    given = GivenBack()
    store, _ = a_store(clock, give_back=given)
    store.index(index_root(corpus), "notes", mode="performance", idle_seconds=300)
    clock.now += 10 * 24 * 3600
    store.release_idle()

    assert given.times == 0


def resident_megabytes() -> float:
    with open("/proc/self/statm", encoding="ascii") as statm:
        pages = int(statm.read().split()[1])
    return pages * os.sysconf("SC_PAGE_SIZE") / 1e6


def test_giving_back_returns_freed_memory_to_the_system() -> None:
    """The real call, not a stand-in: blocks too big for Python's own
    small-object allocator come from glibc's heap, and one kept after them
    holds the heap's top, so glibc returns nothing by itself.

    Only Linux's glibc keeps freed memory until asked, and only Linux has
    `/proc/self/statm` to measure it by. Elsewhere kennis asks nothing, so
    what is asserted there is that the call is harmless - not a skip,
    which `test_platforms.py` allows only for what Windows cannot do."""
    if not sys.platform.startswith("linux"):
        return_freed_memory()
        return
    blocks = [bytes(2048) for _ in range(60_000)]
    keeper = bytes(2048)
    del blocks
    gc.collect()
    before = resident_megabytes()

    return_freed_memory()

    assert before - resident_megabytes() > 50
    assert keeper


def test_the_defaults_are_adaptive_and_five_minutes() -> None:
    retrieval = Settings().retrieval
    assert retrieval.index_memory == DEFAULT_MODE
    assert retrieval.adaptive_minutes == DEFAULT_MINUTES


@pytest.mark.parametrize("minutes", [0, -1])
def test_adaptive_minutes_must_be_more_than_none(minutes: float) -> None:
    with pytest.raises(ValueError):
        Settings.model_validate({"retrieval": {"adaptive_minutes": minutes}})


def test_both_settings_are_offered_and_costed() -> None:
    offered = {question.key for question in every_question()}
    for key in ("retrieval.index_memory", "retrieval.adaptive_minutes"):
        assert key in offered
        assert costs_of(key, "efficient" if key.endswith("memory") else "2")
