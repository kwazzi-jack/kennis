"""A reader's decision to load a document's figures is kept for that
document, and forgotten when it is removed, changed or added back.

Brian, 2026-12-01 (#734): reading a paper again asked again to load its
figures. The decision belongs to the item in the corpus as it was when
the reader made it; any later state of the item is a document the reader
has not looked at.

The expectations are written by hand (#373).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from kennis.cli.__main__ import main
from kennis.engine.corpus.collection import Collection
from kennis.engine.corpus.figure_choices import (
    forget_loading_figures,
    loads_figures,
    remember_loading_figures,
)

PAPER = "# A proposal\n\n![A figure](https://figures.example/one.png)\n\nText.\n"
LOCAL = (
    "--identifier",
    "local:a-proposal",
    "--title",
    "A proposal",
    "--entry-type",
    "report",
)


def run(*arguments: str) -> str:
    result = CliRunner().invoke(main, list(arguments))
    assert result.exit_code == 0, result.output
    return result.output


@pytest.fixture(autouse=True)
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    run("corpus", "init")
    return tmp_path / "corpus"


def a_paper(tmp_path: Path, text: str = PAPER) -> Path:
    path = tmp_path / "drafts" / "proposal.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def document_id(corpus: Path, tmp_path: Path) -> str:
    run("corpus", "add", "-l", str(a_paper(tmp_path)), *LOCAL)
    (document,) = Collection(root=corpus, name="literature").contents().documents
    return document.id


def test_nothing_is_loaded_until_the_reader_says_so(corpus: Path, document_id: str):
    assert not loads_figures(corpus, "literature", document_id)


def test_a_decision_is_kept_for_the_document(corpus: Path, document_id: str):
    remember_loading_figures(corpus, "literature", document_id)

    assert loads_figures(corpus, "literature", document_id)


def test_a_decision_is_for_that_document_only(
    corpus: Path, document_id: str, tmp_path: Path
):
    other = tmp_path / "other.md"
    other.write_text(
        "# Other\n\n![b](https://figures.example/b.png)\n", encoding="utf-8"
    )
    run("corpus", "add", "-n", str(other))
    (note,) = Collection(root=corpus, name="notes").contents().documents

    remember_loading_figures(corpus, "literature", document_id)

    assert not loads_figures(corpus, "notes", note.id)


def test_a_forgotten_decision_loads_nothing(corpus: Path, document_id: str):
    remember_loading_figures(corpus, "literature", document_id)

    forget_loading_figures(corpus, "literature", document_id)

    assert not loads_figures(corpus, "literature", document_id)


def test_a_change_by_hand_forgets_it(corpus: Path, document_id: str):
    """Not yet committed: the content's digest is what differs."""
    remember_loading_figures(corpus, "literature", document_id)
    document = Collection(root=corpus, name="literature").resolve(document_id)
    document.md_path.write_text(
        document.md_path.read_text(encoding="utf-8") + "\nA new paragraph.\n",
        encoding="utf-8",
    )

    assert not loads_figures(corpus, "literature", document_id)


def test_removed_and_restored_forgets_it(corpus: Path, document_id: str):
    """The same identifier and the same bytes: only the history differs."""
    remember_loading_figures(corpus, "literature", document_id)

    run("corpus", "remove", document_id, "--yes")
    run("corpus", "restore", document_id)

    assert Collection(root=corpus, name="literature").resolve(document_id)
    assert not loads_figures(corpus, "literature", document_id)


def test_removed_and_added_again_forgets_it(
    corpus: Path, document_id: str, tmp_path: Path
):
    remember_loading_figures(corpus, "literature", document_id)

    run("corpus", "remove", document_id, "--yes")
    run("corpus", "add", "-l", str(a_paper(tmp_path)), *LOCAL)

    assert Collection(root=corpus, name="literature").resolve(document_id)
    assert not loads_figures(corpus, "literature", document_id)


def test_a_document_that_is_gone_loads_nothing(corpus: Path, document_id: str):
    remember_loading_figures(corpus, "literature", document_id)
    run("corpus", "remove", document_id, "--yes")

    assert not loads_figures(corpus, "literature", document_id)


def test_the_decision_is_kept_where_no_commit_stages_it(corpus: Path, document_id: str):
    remember_loading_figures(corpus, "literature", document_id)

    assert (corpus / ".git" / "kennis-figures.json").is_file()
