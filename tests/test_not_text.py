"""A file that is not text is not kept as a note.

Trial 9.11 (2026-11-28, #716): a PNG added as a note, from the window and
from `kennis corpus add -n`, was written into `notes/` as a fenced block of
its bytes. `read_text_file`'s encoding ladder ends in latin-1, which decodes
anything, and `detect_format` calls an unknown suffix code, so nothing
refused it. `remember --from` read the same file with `Path.read_text` and
failed with a `UnicodeDecodeError` instead.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from kennis.cli.__main__ import main
from kennis.engine.corpus.intake import convert_local_file, read_text_file
from kennis.engine.errors import SourceUnreadable

# The first bytes of a real PNG: its signature and the start of its IHDR
# chunk, whose length field holds NUL bytes, as every image's header does.
PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08"


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    return tmp_path / "corpus"


@pytest.fixture
def corpus(isolated: Path) -> Path:
    assert CliRunner().invoke(main, ["corpus", "init"]).exit_code == 0
    return isolated


@pytest.fixture
def image(tmp_path: Path) -> Path:
    path = tmp_path / "tiny.png"
    path.write_bytes(PNG_BYTES)
    return path


def notes_held(corpus: Path) -> list[Path]:
    return sorted((corpus / "notes").rglob("*.md"))


def test_an_image_is_not_read_as_text(image: Path):
    with pytest.raises(SourceUnreadable, match=r"tiny\.png"):
        read_text_file(image)


def test_an_image_is_not_converted_as_code(image: Path):
    with pytest.raises(SourceUnreadable):
        convert_local_file(image)


def test_text_in_a_windows_encoding_still_reads(tmp_path: Path):
    """The ladder's reason for existing: cp1252 text has no NUL byte."""
    path = tmp_path / "note.txt"
    path.write_bytes(b"caf\xe9 au lait\r\n")

    assert read_text_file(path) == "caf\xe9 au lait\n"


def test_adding_an_image_as_a_note_is_refused(corpus: Path, image: Path):
    result = CliRunner().invoke(main, ["corpus", "add", "-n", str(image)])

    assert result.exit_code == 1, result.output
    assert "tiny.png" in result.output
    assert "not text" in result.output
    assert notes_held(corpus) == []


def test_remembering_an_image_is_refused(corpus: Path, image: Path):
    result = CliRunner().invoke(main, ["remember", "--from", str(image)])

    assert result.exit_code == 1, result.output
    assert "not text" in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert notes_held(corpus) == []
