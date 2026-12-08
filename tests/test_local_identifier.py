"""A paper with no published identifier is given one its reader names.

Trial 2.10 (2026-11-28, #727 and #728): Brian's proposal has no arXiv id,
DOI or bibcode, and `--title` with `--citekey` was refused. Brian, the same
day: a literature document always has material and an identifier; an add
that finds none is refused, online or offline, and the reader may give one.
`--identifier local:<name>` is that one, and `--entry-type` says what the
document is, in biblatex's types, since nothing else can.

The expectations are written by hand (#373).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from kennis.cli.__main__ import main
from kennis.engine.corpus.collection import Collection
from kennis.engine.corpus.ids import derive_id
from kennis.engine.corpus.schema import LiteratureFrontmatter
from kennis.engine.literature.entry_types import entry_type_of_bibtex, entry_type_of_csl
from kennis.engine.literature.identifiers import parse_bibtex

NAME = "welman-phd-proposal"


@pytest.fixture(autouse=True)
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    assert CliRunner().invoke(main, ["corpus", "init"]).exit_code == 0
    return tmp_path / "corpus"


def a_draft(tmp_path: Path, name: str = "main.md", text: str = "First draft.") -> Path:
    path = tmp_path / "drafts" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# A proposal\n\n{text}\n", encoding="utf-8")
    return path


def added(*arguments: str) -> tuple[int, str]:
    result = CliRunner().invoke(main, ["corpus", "add", "-l", *arguments])
    return result.exit_code, result.output


def papers(corpus: Path) -> list[LiteratureFrontmatter]:
    held = Collection(root=corpus, name="literature").contents().documents
    found = [one.frontmatter for one in held]
    assert all(isinstance(one, LiteratureFrontmatter) for one in found)
    return [one for one in found if isinstance(one, LiteratureFrontmatter)]


LOCAL = ("--identifier", f"local:{NAME}", "--title", "PhD proposal")


def test_a_local_identifier_with_a_title_and_a_type_adds_the_paper(
    corpus: Path, tmp_path: Path
):
    status, output = added(str(a_draft(tmp_path)), *LOCAL, "--entry-type", "report")

    assert status == 0, output
    (paper,) = papers(corpus)
    assert paper.title == "PhD proposal"
    assert paper.id_from == f"local:{NAME}"
    assert paper.id == derive_id(f"local:{NAME}")
    assert paper.bib.local == NAME
    assert paper.bib.entry_type == "report"
    assert (paper.bib.doi, paper.bib.arxiv_id, paper.bib.bibcode) == (None, None, None)


def test_a_new_draft_under_the_same_name_is_the_same_paper(
    corpus: Path, tmp_path: Path
):
    """The point of a name over a digest of the file: an export of the same
    work again is the same paper, as a new version of an arXiv paper is."""
    first = a_draft(tmp_path, "one.md", "First draft.")
    second = a_draft(tmp_path, "two.md", "Second draft, revised.")
    assert added(str(first), *LOCAL, "--entry-type", "report")[0] == 0

    status, output = added(str(second), *LOCAL, "--entry-type", "report")

    assert status == 0, output
    assert len(papers(corpus)) == 1
    assert "  = PhD proposal" in output


def test_the_local_name_addresses_the_paper(corpus: Path, tmp_path: Path):
    """As its DOI or arXiv id does a published paper's, bare."""
    assert added(str(a_draft(tmp_path)), *LOCAL, "--entry-type", "report")[0] == 0

    found = Collection(root=corpus, name="literature").resolve(NAME)

    assert found.frontmatter.title == "PhD proposal"


def test_a_local_identifier_needs_a_title(corpus: Path, tmp_path: Path):
    status, output = added(
        str(a_draft(tmp_path)),
        "--identifier",
        f"local:{NAME}",
        "--entry-type",
        "report",
    )

    assert status == 1, output
    assert "needs a title" in output
    assert "corpus add --help" in output
    assert papers(corpus) == []


def test_a_local_identifier_needs_an_entry_type(corpus: Path, tmp_path: Path):
    status, output = added(str(a_draft(tmp_path)), *LOCAL)

    assert status == 1, output
    assert "needs an entry type" in output
    assert "corpus add --help" in output
    assert papers(corpus) == []


@pytest.mark.parametrize(
    "name", ["Welman PhD", "welman_phd", "", "-leading", "trailing-", "a/b"]
)
def test_a_local_name_is_lowercase_letters_digits_and_hyphens(
    corpus: Path, tmp_path: Path, name: str
):
    status, output = added(
        str(a_draft(tmp_path)),
        "--identifier",
        f"local:{name}",
        "--title",
        "PhD proposal",
        "--entry-type",
        "report",
    )

    assert status != 0, output
    assert papers(corpus) == []


def test_an_entry_type_that_is_not_biblatex_s_is_refused(corpus: Path, tmp_path: Path):
    status, output = added(str(a_draft(tmp_path)), *LOCAL, "--entry-type", "essay")

    assert status != 0, output
    assert "essay" in output
    assert papers(corpus) == []


def test_without_an_identifier_found_or_given_the_add_is_still_refused(
    corpus: Path, tmp_path: Path
):
    """Brian: rejected, online or offline, unless the reader gives one."""
    status, output = added(str(a_draft(tmp_path)), "--title", "PhD proposal")

    assert status == 1, output
    assert papers(corpus) == []


# ---------------------------------------------------------------------------
# Where an entry type comes from
# ---------------------------------------------------------------------------


def test_a_bib_entry_s_type_is_kept():
    (entry,) = parse_bibtex(
        "@inproceedings{key2024,\n  title = {A Talk},\n  year = {2024}\n}\n"
    )

    assert entry.entry_type == "inproceedings"


@pytest.mark.parametrize(
    ("bibtex", "biblatex"),
    [
        ("phdthesis", "thesis"),
        ("mastersthesis", "thesis"),
        ("techreport", "report"),
        ("conference", "inproceedings"),
        ("electronic", "online"),
        ("www", "online"),
        ("Article", "article"),
        ("misc", "misc"),
    ],
)
def test_bibtex_s_names_become_biblatex_s(bibtex: str, biblatex: str):
    assert entry_type_of_bibtex(bibtex) == biblatex


def test_a_bibtex_type_biblatex_lacks_is_none():
    assert entry_type_of_bibtex("nonsense") is None


@pytest.mark.parametrize(
    ("csl", "biblatex"),
    [
        ("article-journal", "article"),
        ("paper-conference", "inproceedings"),
        ("chapter", "incollection"),
        ("book", "book"),
        ("report", "report"),
        ("thesis", "thesis"),
        ("dataset", "dataset"),
        ("posted-content", "online"),
        ("webpage", "online"),
        ("something-new", "misc"),
    ],
)
def test_a_registry_s_type_becomes_biblatex_s(csl: str, biblatex: str):
    assert entry_type_of_csl(csl) == biblatex


# ---------------------------------------------------------------------------
# The preview says what the add would (#728, the window's add)
# ---------------------------------------------------------------------------


def test_a_local_name_previews_as_the_reader_s_own_paper(corpus: Path):
    from kennis.engine.corpus.preview import preview_paper

    preview = preview_paper(Collection(root=corpus, name="literature"), f"local:{NAME}")

    assert preview.local_name == NAME
    assert preview.local_refused is None
    assert preview.refusal is None
    assert not preview.looked_up, "nothing outside describes it, so nobody is asked"


def test_a_local_name_written_wrongly_previews_as_the_add_s_refusal(corpus: Path):
    from kennis.engine.corpus.preview import preview_paper

    preview = preview_paper(
        Collection(root=corpus, name="literature"), "local:PhD Proposal"
    )

    assert preview.local_name is None
    assert preview.local_refused is not None
    assert "lowercase letters and digits" in preview.local_refused


def test_a_local_name_already_held_previews_as_the_same_paper(
    corpus: Path, tmp_path: Path
):
    from kennis.engine.corpus.preview import preview_paper
    from kennis.engine.refusals import SamePaper

    code, output = added(str(a_draft(tmp_path)), *LOCAL, "--entry-type", "unpublished")
    assert code == 0, output

    preview = preview_paper(Collection(root=corpus, name="literature"), f"local:{NAME}")

    assert isinstance(preview.refusal, SamePaper)


def test_the_identifier_as_given_addresses_the_paper(corpus: Path, tmp_path: Path):
    """`--identifier local:<name>` is what the reader typed, so `kennis read
    local:<name>` finds the paper as the bare name does (2026-12-02)."""
    code, output = added(str(a_draft(tmp_path)), *LOCAL, "--entry-type", "report")
    assert code == 0, output

    read = CliRunner().invoke(main, ["read", f"local:{NAME}"])

    assert read.exit_code == 0, read.output
    assert "PhD proposal" in read.output
