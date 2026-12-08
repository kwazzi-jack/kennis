"""The window's pages read what they show once, not on every request
(Brian, 2026-12-06: "things are quite slow lately"; sketch
`2026-12-06-window-speed`, concern #749).

Measured on Brian's corpus before the change: every page verified every
installed pack's files (219 MB of a pack's PDFs, 0.55 s a page) to draw a
count in the pane, and a document page read its whole collection seven
times (1068 documents, 2.0 s) to find one document. So "read once" is the
property, counted here by the calls that read.
"""

from __future__ import annotations

import os
import stat
from collections import OrderedDict
from pathlib import Path

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from kennis import holdings as holdings_module
from kennis.cli.__main__ import main
from kennis.context import existing_corpus
from kennis.engine.corpus import collection as collection_module
from kennis.engine.corpus.collection import resolve_in
from kennis.engine.errors import DocumentNotFound
from kennis.engine.pack import content as content_module
from kennis.engine.pack import installed as installed_module
from kennis.engine.pack.installed import list_installed
from kennis.engine.pack.store import install_pack, pack_root
from kennis.finding import resolve_document
from kennis.gui import pane as pane_module
from kennis.gui.app import build_app
from kennis.holdings import held_contents, installed_pack_count
from test_pack_installed import a_provider

TOKEN = "speed-token"


@pytest.fixture
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    assert CliRunner().invoke(main, ["corpus", "init"]).exit_code == 0
    for name in ("gains", "phases", "beams"):
        a_note(tmp_path, name, f"Calibration of {name}.")
    return tmp_path / "corpus"


def a_note(tmp_path: Path, name: str, body: str) -> None:
    source = tmp_path / "sources" / f"{name}.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(f"# {name}\n\n{body}\n", encoding="utf-8")
    assert CliRunner().invoke(main, ["corpus", "add", "-n", str(source)]).exit_code == 0


class Reads:
    """Counts the documents read from disk, by path."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.paths: list[Path] = []
        real = collection_module.read_document

        def counted(path: Path, *, collection: str) -> object:
            self.paths.append(path)
            return real(path, collection=collection)

        monkeypatch.setattr(collection_module, "read_document", counted)


def note_paths(corpus: Path) -> list[Path]:
    return sorted((corpus / "notes").rglob("*.md"))


# ---------------------------------------------------------------------------
# A collection is read once while it is unchanged
# ---------------------------------------------------------------------------


def test_a_collection_is_read_once_while_unchanged(
    corpus: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = Reads(monkeypatch)
    first = held_contents(corpus, "notes")
    second = held_contents(corpus, "notes")

    assert len(first.documents) == 3
    assert second is first
    assert len(reads.paths) == 3


def test_finding_a_document_twice_reads_its_collection_once(
    corpus: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = Reads(monkeypatch)
    context = existing_corpus()
    for _ in range(2):
        where, document = resolve_document(context, "gains", "notes")
        assert where.name == "notes"
        assert document.frontmatter.title == "gains"

    assert len(reads.paths) == 3


def test_a_document_edited_by_hand_is_read_again(corpus: Path) -> None:
    held_contents(corpus, "notes")
    path = next(path for path in note_paths(corpus) if "phases" in path.name)
    text = path.read_text(encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IWRITE)
    path.write_text(text.replace("Calibration of phases.", "Edited."), encoding="utf-8")

    bodies = {each.body.strip() for each in held_contents(corpus, "notes").documents}

    assert "# phases\n\nEdited." in bodies or "Edited." in bodies


def test_an_edit_keeping_the_size_and_the_time_is_still_seen_by_inode(
    corpus: Path,
) -> None:
    """A write by replacement - how kennis writes - is a new inode even when
    the size and the time agree with the old file's."""
    held_contents(corpus, "notes")
    path = next(path for path in note_paths(corpus) if "gains" in path.name)
    before = path.stat()
    text = path.read_text(encoding="utf-8").replace("gains.", "GAINS.")
    replacement = path.with_name(path.name + ".new")
    replacement.write_text(text, encoding="utf-8")
    os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.replace(replacement, path)

    bodies = [each.body for each in held_contents(corpus, "notes").documents]

    assert any("GAINS." in body for body in bodies)


def test_an_added_document_is_found(corpus: Path, tmp_path: Path) -> None:
    held_contents(corpus, "notes")
    a_note(tmp_path, "fringes", "Fringe rates.")

    found = resolve_in(held_contents(corpus, "notes"), "fringes", collection="notes")

    assert found.frontmatter.title == "fringes"


def test_a_removed_document_is_not_found(corpus: Path) -> None:
    held_contents(corpus, "notes")
    assert (
        CliRunner().invoke(main, ["corpus", "remove", "beams", "--yes"]).exit_code == 0
    )

    with pytest.raises(DocumentNotFound):
        resolve_document(existing_corpus(), "beams", "notes")


def test_a_document_moved_into_a_group_is_found_where_it_is(corpus: Path) -> None:
    held_contents(corpus, "notes")
    path = next(path for path in note_paths(corpus) if "beams" in path.name)
    group = corpus / "notes" / "imaging"
    group.mkdir()
    path.rename(group / path.name)

    _, document = resolve_document(existing_corpus(), "beams", "notes")

    assert document.md_path == group / path.name


# ---------------------------------------------------------------------------
# A page's pane counts packs without verifying them, and is drawn once
# ---------------------------------------------------------------------------


@pytest.fixture
def with_a_pack(corpus: Path, tmp_path: Path) -> Path:
    install_pack(
        corpus,
        a_provider(
            tmp_path / "provider",
            identifier="alpha",
            files={"notes/one.md": "One.\n", "notes/two.md": "Two.\n"},
        ),
    )
    return corpus


class Digests:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.count = 0
        real = content_module.content_digest

        def counted(data: bytes) -> str:
            self.count += 1
            return real(data)

        monkeypatch.setattr(installed_module, "content_digest", counted)


def a_client() -> TestClient:
    return TestClient(build_app(TOKEN), follow_redirects=False)


def page(client: TestClient, route: str) -> str:
    answer = client.get(route, params={"token": TOKEN})
    assert answer.status_code == 200, answer.text[:400]
    return answer.text


def test_the_pane_counts_packs_without_reading_their_files(
    with_a_pack: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    digests = Digests(monkeypatch)
    client = a_client()

    page(client, "/strip/status")

    assert installed_pack_count(existing_corpus()) == 1
    assert digests.count == 0


def test_a_page_draws_its_pane_once(
    corpus: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawn: list[object] = []
    real = pane_module._pane_of

    def counted(request: object) -> object:
        drawn.append(request)
        return real(request)

    monkeypatch.setattr(pane_module, "_pane_of", counted)
    client = a_client()

    page(client, "/")

    assert len(drawn) == 1


def test_a_pack_file_is_hashed_once_while_unchanged(
    with_a_pack: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    digests = Digests(monkeypatch)
    first = list_installed(with_a_pack)
    hashed = digests.count
    second = list_installed(with_a_pack)

    assert hashed > 0
    assert digests.count == hashed
    assert first.packs[0].verified and second.packs[0].verified


def test_a_pack_file_damaged_after_it_was_verified_fails_verification(
    with_a_pack: Path,
) -> None:
    assert list_installed(with_a_pack).packs[0].verified
    damaged = next(
        path
        for path in pack_root(with_a_pack, "alpha").rglob("*.md")
        if path.name == "one.md"
    )
    damaged.chmod(damaged.stat().st_mode | stat.S_IWRITE)
    damaged.write_text("Changed by hand.\n", encoding="utf-8")

    assert not list_installed(with_a_pack).packs[0].verified


def test_a_document_page_reads_its_collection_once(
    corpus: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page finds its document, its reference and its tags: each asked
    the whole collection again (#749)."""
    _, document = resolve_document(existing_corpus(), "gains", "notes")
    monkeypatch.setattr(holdings_module, "_WALKED", OrderedDict())
    reads = Reads(monkeypatch)
    client = a_client()

    for _ in range(2):
        shown = page(client, f"/document/notes/{document.id}")
        assert "Calibration of gains." in shown

    assert len(reads.paths) == 3
