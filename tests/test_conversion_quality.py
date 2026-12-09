"""A converted document records the quality it was converted at.

Brian, 2026-12-09: `conversion.quality` decides how good a paper's text
is, and nothing kept the choice, so a paper converted at the fastest tier
could not be told from one converted at the best. `source.quality` keeps
it, in the `source` block every collection's frontmatter shares, because
the frontmatter is the same whatever the document is.

The value is the converter's own name for it (MinerU's tier, Datalab's
mode), not the setting's: the setting's names have changed once, and a
record must not change meaning when a setting is renamed.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest
import yaml
from click.testing import CliRunner

from kennis.cli.__main__ import main
from kennis.engine.corpus import add as adding
from kennis.engine.corpus import intake
from kennis.engine.corpus.collection import Collection
from kennis.engine.corpus.converters import ConversionBatch
from kennis.engine.corpus.document import Document
from kennis.engine.corpus.sync import sync_corpus
from kennis.engine.history.repository import initialise_corpus
from kennis.engine.pack.store import install_pack
from kennis.engine.pack.update import update_pack

TIER = "basic"


class TieredConverter:
    """Converts at a named tier and counts what it was asked to convert."""

    name = "mineru"
    formats = frozenset({"pdf"})

    def __init__(self, variant: str = TIER) -> None:
        self.variant = variant
        self.converted: list[Path] = []

    def is_available(self) -> bool:
        return True

    def install_hint(self) -> str:
        return "install it"

    def convert(self, paths: Sequence[Path]) -> ConversionBatch:
        self.converted.extend(paths)
        return ConversionBatch(
            markdown={path: f"# {path.stem}\n\nConverted.\n" for path in paths},
        )


@pytest.fixture
def converter(monkeypatch: pytest.MonkeyPatch) -> TieredConverter:
    chosen = TieredConverter()
    monkeypatch.setattr(adding, "default_converter", lambda device=None: chosen)
    monkeypatch.setattr(intake, "default_converter", lambda device=None: chosen)
    return chosen


@pytest.fixture
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    assert CliRunner().invoke(main, ["corpus", "init"]).exit_code == 0
    return tmp_path / "corpus"


def a_file(path: Path, body: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return path


def only(corpus: Path, collection: str) -> Document:
    [document] = Collection(root=corpus, name=collection).contents().documents
    return document


def source_on_disk(document: Document) -> dict[str, object]:
    """The `source` block as written, so the test reads the file and not
    the model that wrote it."""
    text = document.md_path.read_text(encoding="utf-8")
    header = text.split("---\n", 2)[1]
    source = yaml.safe_load(header)["source"]
    assert isinstance(source, dict)
    return source


def add(*arguments: str) -> None:
    result = CliRunner().invoke(main, ["corpus", "add", *arguments])
    assert result.exit_code == 0, result.output


def test_a_converted_note_records_its_quality(
    corpus: Path, tmp_path: Path, converter: TieredConverter
):
    add("-n", str(a_file(tmp_path / "talk.pdf", b"%PDF talk\n")))

    source = source_on_disk(only(corpus, "notes"))
    assert source["via"] == "mineru"
    assert source["quality"] == TIER


def test_a_converted_paper_records_its_quality(
    corpus: Path, tmp_path: Path, converter: TieredConverter
):
    paper = a_file(tmp_path / "paper.pdf", b"%PDF paper\n")
    add(
        "-l",
        str(paper),
        "--identifier",
        "local:a-paper",
        "--title",
        "A paper",
        "--entry-type",
        "report",
    )

    assert source_on_disk(only(corpus, "literature"))["quality"] == TIER


def test_a_conversion_kept_from_an_earlier_add_records_its_quality(
    corpus: Path, tmp_path: Path, converter: TieredConverter
):
    """The kept conversion is filed by the tier, so the tier it names is
    the one that made the text, not merely the one set now."""
    talk = a_file(tmp_path / "talk.pdf", b"%PDF talk\n")
    add("-n", str(talk))
    document = only(corpus, "notes")
    assert (
        CliRunner().invoke(main, ["corpus", "remove", "--yes", document.id]).exit_code
        == 0
    )

    add("-n", str(talk))

    assert converter.converted == [talk], "the second add converted again"
    assert source_on_disk(only(corpus, "notes"))["quality"] == TIER


def test_a_document_nothing_converted_has_no_quality(
    corpus: Path, tmp_path: Path, converter: TieredConverter
):
    """Markdown is taken as it is: there was no quality to choose."""
    add("-n", str(a_file(tmp_path / "plain.md", b"# Plain\n\nText.\n")))

    source = source_on_disk(only(corpus, "notes"))
    assert source["via"] == "verbatim"
    assert "quality" not in source


def test_a_converter_with_no_variant_records_none(
    corpus: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """An empty name is not a quality, and is not written as one."""
    chosen = TieredConverter(variant="")
    monkeypatch.setattr(adding, "default_converter", lambda device=None: chosen)

    add("-n", str(a_file(tmp_path / "talk.pdf", b"%PDF talk\n")))

    assert "quality" not in source_on_disk(only(corpus, "notes"))


PACK = """\
kennis:
  schema_version: 1
pack:
  id: alpha
  name: Alpha
  version: "1.0.0"
corpus:
  notes:
    - file: files/notes/smearing.pdf
      title: "Time smearing"
"""


def test_a_pdf_a_pack_ships_records_its_quality(
    tmp_path: Path, converter: TieredConverter
):
    root = tmp_path / "corpus"
    root.mkdir()
    initialise_corpus(root)
    provider = tmp_path / "provider"
    a_file(provider / "files" / "notes" / "smearing.pdf", b"%PDF smearing\n")
    pack = provider / "alpha.ken.yml"
    pack.write_text(PACK, encoding="utf-8")
    update_pack(pack)
    install_pack(root, pack)
    nowhere = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(503))
    )

    report = sync_corpus(root, arxiv=nowhere, client=nowhere, request_delay_seconds=0)

    assert report.failed == ()
    source = source_on_disk(only(root, "notes"))
    assert source["via"] == "pack"
    assert source["quality"] == TIER
