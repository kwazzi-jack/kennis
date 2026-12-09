"""A paper refused for want of an identity is added when its reader names one.

Brian, 2026-12-09. The refusal (`NoIdentity`) tells the reader to give
`--identifier`; nothing ran that advice. Followed from the command line,
it must add the paper under the identifier given, exit 0, and not convert
the paper again: the refused add kept its conversion
(`.git/kennis-conversions/`), and a retry that converted again would cost
a MinerU run, or money with a hosted converter, for nothing.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest
from click.testing import CliRunner

from kennis.cli.__main__ import main
from kennis.cli.exits import ExitStatus
from kennis.engine.corpus import add as adding
from kennis.engine.corpus.collection import Collection
from kennis.engine.corpus.converters import ConversionBatch
from kennis.engine.corpus.ids import derive_id
from kennis.engine.corpus.schema import LiteratureFrontmatter

NAME = "a-paper-with-no-identifier"


class NamelessConverter:
    """Converts a paper whose pages name no identifier at all."""

    name = "mineru"
    variant = "standard"
    formats = frozenset({"pdf"})

    def __init__(self) -> None:
        self.converted: list[Path] = []

    def is_available(self) -> bool:
        return True

    def install_hint(self) -> str:
        return "install it"

    def convert(self, paths: Sequence[Path]) -> ConversionBatch:
        self.converted.extend(paths)
        return ConversionBatch(
            markdown={path: "# A paper\n\nIts text.\n" for path in paths},
            front_page={path: "A paper, by its author" for path in paths},
            stamps={path: "" for path in paths},
        )


@pytest.fixture
def converter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> NamelessConverter:
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    assert CliRunner().invoke(main, ["corpus", "init"]).exit_code == 0
    chosen = NamelessConverter()
    monkeypatch.setattr(adding, "default_converter", lambda device=None: chosen)
    return chosen


def papers(corpus: Path) -> list[LiteratureFrontmatter]:
    held = Collection(root=corpus, name="literature").contents().documents
    found = [one.frontmatter for one in held]
    return [one for one in found if isinstance(one, LiteratureFrontmatter)]


def test_a_refused_paper_is_added_when_retried_with_an_identifier(
    converter: NamelessConverter, tmp_path: Path
):
    corpus = tmp_path / "corpus"
    paper = tmp_path / "paper.pdf"
    paper.write_bytes(b"%PDF a paper\n")

    refused = CliRunner().invoke(main, ["corpus", "add", "-l", str(paper)])

    assert refused.exit_code == ExitStatus.FAILED, refused.output
    assert "--identifier" in refused.output
    assert papers(corpus) == []

    retried = CliRunner().invoke(
        main,
        [
            "corpus",
            "add",
            "-l",
            str(paper),
            "--identifier",
            f"local:{NAME}",
            "--title",
            "A paper",
            "--entry-type",
            "report",
        ],
    )

    assert retried.exit_code == ExitStatus.DONE, retried.output
    [added] = papers(corpus)
    assert added.id_from == f"local:{NAME}"
    assert added.id == derive_id(f"local:{NAME}")
    assert added.title == "A paper"
    assert converter.converted == [paper], "the retry converted the paper again"
    assert "not converted again" in " ".join(retried.output.split())
