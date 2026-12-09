"""A pack's notes are described as a pack's, and a search can be kept to
one owner (boepie's issue, agreed by Brian 2026-12-09).

boepie's `radio-data-reduction` ships its guides into the machine-wide
`notes` collection, filed under `notes/<pack id>/` with `owner:
pack:<id>`. Before this, an agent was told every note was the user's own
and could take a pack's guide for a decision the user made; nothing
filtered a search by pack, and the MCP `search` could not filter by group
at all. A filter by folder alone is not a filter by pack: it misses a
pack's top-level note and takes in a note of the user's filed in a folder
of the same name, which is the corpus this fixture builds.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from click.testing import CliRunner
from fastapi.testclient import TestClient

from kennis.cli.__main__ import main
from kennis.engine.errors import InputError
from kennis.engine.rag.models import Chunk, Filter
from kennis.gui.app import build_app
from kennis.mcp.instructions import instructions_for
from kennis.mcp.tools.corpus import list_corpus
from kennis.mcp.tools.search import search

TOKEN = "a-test-token"
PACK_ID = "reduction"
QUERY = "calibration"

PACK = f"""\
kennis:
  schema_version: 1
pack:
  id: {PACK_ID}
  name: Reduction
  version: "1.0.0"
corpus:
  notes:
    - file: files/landing.md
      title: "Landing"
    - file: files/playbooks/selfcal.md
      title: "Selfcal playbook"
      group: playbooks
"""

FILES = {
    "files/landing.md": "# Landing\n\nThe pack's calibration guides start here.\n",
    "files/playbooks/selfcal.md": "# Selfcal\n\nA calibration playbook for selfcal.\n",
}


@pytest.fixture
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The user's note, filed in a folder named as the pack's, and the
    pack's two notes, one at its top level; all indexed."""
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    run = CliRunner()
    assert run.invoke(main, ["corpus", "init"]).exit_code == 0

    mine = tmp_path / "sources" / "decision.md"
    mine.parent.mkdir(parents=True)
    mine.write_text(
        "# Decision\n\nWe settled our calibration on two passes.\n", encoding="utf-8"
    )
    added = run.invoke(
        main,
        [
            "corpus",
            "add",
            "-n",
            str(mine),
            "--group",
            f"{PACK_ID}/mine",
            # A title, so a hit's headline names it as the pack's notes' do.
            "--title",
            "Decision",
        ],
    )
    assert added.exit_code == 0, added.output

    provider = tmp_path / "provider"
    for relative, text in FILES.items():
        path = provider / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    pack = provider / f"{PACK_ID}.ken.yml"
    pack.write_text(PACK, encoding="utf-8")
    for command in (
        ["pack", "update", str(pack)],
        ["pack", "install", str(pack)],
        ["corpus", "sync"],
        ["corpus", "index"],
    ):
        result = run.invoke(main, command)
        assert result.exit_code == 0, (command, result.output)
    return tmp_path / "corpus"


def titles_in(answer: str) -> set[str]:
    return {
        title
        for title in ("Decision", "Landing", "Selfcal playbook")
        if title in answer
    }


# ---------------------------------------------------------------------------
# 1. What an agent is told
# ---------------------------------------------------------------------------


def test_the_instructions_do_not_call_every_note_the_user_s_own():
    text = " ".join(instructions_for(()).split())

    assert "entirely the user's own" not in text
    assert "notes/<pack id>/" in text
    assert "pack:<id>" in text


def test_the_search_tool_says_notes_hold_what_packs_ship():
    described = " ".join((search.__doc__ or "").split())

    assert "notes/<pack id>/" in described
    assert "owners" in described


def test_a_hit_from_a_pack_s_note_names_its_pack(corpus: Path):
    answer = search(QUERY, ["notes"], top_k=10)
    lines = answer.splitlines()

    for title in ("Landing", "Selfcal playbook"):
        headline = next(n for n, line in enumerate(lines) if title in line)
        assert f"pack:{PACK_ID}" in lines[headline + 1], answer
    headline = next(n for n, line in enumerate(lines) if "Decision" in line)
    assert "pack:" not in lines[headline + 1], answer


def test_the_command_line_names_the_pack_too(corpus: Path):
    result = CliRunner().invoke(main, ["search", "--collection", "notes", QUERY])

    assert result.exit_code == 0, result.output
    assert f"pack:{PACK_ID}" in result.output


# ---------------------------------------------------------------------------
# 2. Keeping a search to one owner
# ---------------------------------------------------------------------------


def test_an_agent_keeps_a_search_to_one_pack(corpus: Path):
    answer = search(QUERY, ["notes"], top_k=10, owners=[f"pack:{PACK_ID}"])

    # The top-level note included, the user's note in the pack's folder not.
    assert titles_in(answer) == {"Landing", "Selfcal playbook"}


def test_an_agent_keeps_a_search_to_the_user_s_own(corpus: Path):
    answer = search(QUERY, ["notes"], top_k=10, owners=["user"])

    assert titles_in(answer) == {"Decision"}


def test_an_agent_keeps_a_search_to_a_group(corpus: Path):
    answer = search(QUERY, ["notes"], top_k=10, groups=[f"{PACK_ID}/playbooks"])

    assert titles_in(answer) == {"Selfcal playbook"}


@pytest.mark.parametrize("owner", [PACK_ID, "pack:nothing-installed", "mine"])
def test_an_owner_that_owns_nothing_is_refused_with_the_owners_there_are(
    corpus: Path, owner: str
):
    """A typo must not read as a search that found nothing."""
    with pytest.raises(InputError) as refused:
        search(QUERY, ["notes"], owners=[owner])

    assert "user" in str(refused.value)
    assert f"pack:{PACK_ID}" in str(refused.value)


def test_a_chunk_with_no_owner_is_read_as_the_absent_value():
    """A context bundle's file and an annotation on one carry no owner,
    and are the user's own."""
    bare = Chunk(
        id="d::0",
        collection="context",
        document_id="d",
        chunk_index=0,
        text="t",
        source_path="p",
        char_start=0,
        char_end=1,
    )
    kept = Filter(field="owner", op="in", value=["user"], absent="user").predicate()
    dropped = Filter(field="owner", op="in", value=["pack:x"], absent="user")

    assert kept(bare)
    assert not dropped.predicate()(bare)


def test_the_command_line_keeps_a_search_to_one_owner(corpus: Path):
    run = CliRunner()

    packs = run.invoke(
        main, ["search", "--collection", "notes", "--owner", f"pack:{PACK_ID}", QUERY]
    )
    mine = run.invoke(
        main, ["search", "--collection", "notes", "--owner", "user", QUERY]
    )

    assert packs.exit_code == 0, packs.output
    assert titles_in(packs.output) == {"Landing", "Selfcal playbook"}
    assert mine.exit_code == 0, mine.output
    assert titles_in(mine.output) == {"Decision"}


def opened() -> TestClient:
    client = TestClient(build_app(TOKEN), follow_redirects=False)
    assert client.get("/", params={"token": TOKEN}).status_code == 200
    return client


def test_the_window_offers_each_owner_and_keeps_a_search_to_one(corpus: Path):
    client = opened()
    page = BeautifulSoup(
        client.get("/", params={"q": QUERY, "scope": "notes"}).text, "html.parser"
    )
    [chooser] = page.select("form select[name=owner]")
    offered = [option.get("value") for option in chooser.select("option")]
    assert offered == ["", "user", f"pack:{PACK_ID}"]

    # The form as the page drew it, with the pack chosen.
    form = chooser.find_parent("form")
    assert form is not None
    fields = {
        str(field["name"]): str(field.get("value", ""))
        for field in form.select("input[name], select[name]")
        if field.name == "input"
    }
    fields.update({"q": QUERY, "scope": "notes", "owner": f"pack:{PACK_ID}"})
    kept = BeautifulSoup(client.get("/", params=fields).text, "html.parser")

    shown = " ".join(hit.get_text(" ", strip=True) for hit in kept.select(".hit"))
    assert titles_in(shown) == {"Landing", "Selfcal playbook"}
    [chosen] = kept.select("select[name=owner] option[selected]")
    assert chosen.get("value") == f"pack:{PACK_ID}"


def test_list_corpus_names_the_packs_that_own_notes(corpus: Path):
    said = list_corpus("notes")

    assert f"pack:{PACK_ID}" in said
    row = next(line for line in said.splitlines() if f"pack:{PACK_ID}" in line)
    assert "2" in row


# ---------------------------------------------------------------------------
# 3. Context hints for a pack with no context
# ---------------------------------------------------------------------------


def a_pack_file(tmp_path: Path, *, with_context: bool) -> Path:
    provider = tmp_path / ("with" if with_context else "without")
    (provider / "context").mkdir(parents=True)
    (provider / "context" / "rules.md").write_text("# Rules\n", encoding="utf-8")
    declared = "context:\n  - source: context/\n" if with_context else ""
    path = provider / "alpha.ken.yml"
    path.write_text(
        "kennis:\n  schema_version: 1\npack:\n  id: alpha\n  name: Alpha\n"
        f'  version: "1.0.0"\n{declared}',
        encoding="utf-8",
    )
    assert CliRunner().invoke(main, ["pack", "update", str(path)]).exit_code == 0
    return path


@pytest.fixture
def empty_corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    assert CliRunner().invoke(main, ["corpus", "init"]).exit_code == 0


@pytest.mark.parametrize("with_context", [False, True])
def test_install_and_uninstall_name_context_only_for_a_pack_with_some(
    empty_corpus: None, tmp_path: Path, with_context: bool
):
    run = CliRunner()

    installed = run.invoke(
        main, ["pack", "install", str(a_pack_file(tmp_path, with_context=with_context))]
    )
    removed = run.invoke(main, ["pack", "uninstall", "alpha"])

    assert installed.exit_code == 0, installed.output
    assert removed.exit_code == 0, removed.output
    assert ("kennis context packs alpha" in installed.output) is with_context
    assert ("kennis context sync" in removed.output) is with_context
    # The closing sentences speak of a project only for a pack with context.
    said_installing = " ".join(installed.output.split())
    said_removing = " ".join(removed.output.split())
    assert ("a project reads its context" in said_installing) is with_context
    assert ("each project keeps its copies" in said_removing) is with_context
    # The corpus's own next step is there either way.
    assert "kennis corpus sync" in installed.output
    assert "kennis corpus sync" in removed.output


# ---------------------------------------------------------------------------
# 4. A failure is told on stderr
# ---------------------------------------------------------------------------


def test_a_failed_command_says_why_on_stderr_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """No corpus, so the command refuses: the `error:` line and the
    command that resolves it are on stderr, and stdout is empty, as it is
    for `pack list --json`."""
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "nowhere"))

    result = CliRunner().invoke(main, ["corpus", "list"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "error:" in result.stderr
    assert "kennis corpus init" in result.stderr
