"""`kennis pack validate` at the command line. Milestone 7 unit 2.

The engine tests decide what is found; these decide what a reader is told
and what a pipeline's exit code is.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from by_hand import deleted_by_hand
from held import held_for_a_moment
from kennis.cli.__main__ import main
from kennis.engine.pack.store import STATE_FILENAME, pack_root
from kennis.engine.pack.validate import content_digest
from kennis.render.machine_readable import PackListDocument

HEADER = """
kennis:
  schema_version: 1
pack:
  id: boepie
  name: "stimela pipelines"
  version: "0.1.0"
"""


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    return tmp_path


@pytest.fixture
def run() -> CliRunner:
    return CliRunner()


@pytest.fixture
def corpus(run: CliRunner, isolated: Path) -> Path:
    result = run.invoke(main, ["corpus", "init"])
    assert result.exit_code == 0, result.output
    return isolated / "corpus"


def a_provider(root: Path, run: CliRunner) -> Path:
    """A pack with content, updated, as a provider would hand it over."""
    (root / "notes").mkdir(parents=True, exist_ok=True)
    (root / "notes" / "conventions.md").write_text("Recipes.\n", encoding="utf-8")
    path = root / "p.ken.yml"
    path.write_text(
        HEADER + "corpus:\n  notes:\n    - source: notes/\n", encoding="utf-8"
    )
    assert run.invoke(main, ["pack", "update", str(path)]).exit_code == 0
    return path


def a_pack_file(root: Path, body: str = HEADER) -> Path:
    path = root / "stimela.ken.yml"
    path.write_text(body, encoding="utf-8")
    return path


def test_init_writes_a_file_named_for_the_pack(
    run: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(tmp_path)

    result = run.invoke(main, ["pack", "init", "--id", "boepie", "--name", "n"])

    assert result.exit_code == 0, result.output
    assert (tmp_path / "boepie.ken.yml").is_file()


def test_init_refuses_an_existing_file_without_naming_a_command(
    run: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """`PackInvalid` points at `kennis pack validate` by default, and
    validating the file you just failed to overwrite answers a question
    nobody asked. Found by running the command; rule 4.4 is about commands
    that do not run, and this is one that runs and does not help."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "boepie.ken.yml").write_text("corpus: {}\n", encoding="utf-8")

    result = run.invoke(main, ["pack", "init", "--id", "boepie", "--name", "n"])

    assert result.exit_code != 0
    assert "already exists" in result.output
    assert "kennis pack validate" not in result.output


def test_init_then_validate_is_a_clean_round_trip(
    run: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The scaffold is the first pack file every provider has, so a scaffold
    its own validator complains about would be the worst possible start."""
    monkeypatch.chdir(tmp_path)
    run.invoke(main, ["pack", "init", "--id", "boepie", "--name", "n"])

    result = run.invoke(main, ["pack", "validate", "boepie.ken.yml"])

    assert result.exit_code == 0, result.output


def test_a_valid_pack_exits_zero_and_names_it(run: CliRunner, tmp_path: Path):
    result = run.invoke(main, ["pack", "validate", str(a_pack_file(tmp_path))])

    assert result.exit_code == 0, result.output
    assert "boepie" in result.output
    assert "0.1.0" in result.output


def test_a_pack_with_no_generated_block_says_no_digest_was_checked(
    run: CliRunner, tmp_path: Path
):
    """A bare "valid" would use one word for two different amounts of
    checking, and a forgotten `pack update` is exactly what a release
    pipeline runs this command to catch."""
    result = run.invoke(main, ["pack", "validate", str(a_pack_file(tmp_path))])

    assert "no digest was checked" in result.output
    assert "Checked" in result.output


def test_a_stale_digest_exits_non_zero_so_a_pipeline_stops(
    run: CliRunner, tmp_path: Path
):
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "one.md").write_text("Edited.\n", encoding="utf-8")
    body = (
        HEADER
        + "corpus:\n  notes:\n    - source: notes/\n"
        + "generated:\n"
        + '  at: "2026-09-26T00:00:00Z"\n'
        + '  by: "kennis 0.2.0"\n'
        + "  content:\n    notes:\n      - source: notes/\n        files:\n"
        + f'          "one.md": "{content_digest(b"stale")}"\n'
    )

    result = run.invoke(main, ["pack", "validate", str(a_pack_file(tmp_path, body))])

    assert result.exit_code == 1
    assert "notes/one.md" in result.output


def test_a_digest_problem_names_the_command_that_fixes_it_once(
    run: CliRunner, tmp_path: Path
):
    """Rule 4.4, now satisfiable: `kennis pack update` exists. Printed once
    beside the count rather than on each finding, because all three digest
    findings have the same cause and the same fix. Concern #258."""
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "one.md").write_text("Body.\n", encoding="utf-8")
    (notes / "two.md").write_text("Body.\n", encoding="utf-8")
    body = (
        HEADER
        + "corpus:\n  notes:\n    - source: notes/\n"
        + "generated:\n"
        + '  at: "2026-09-26T00:00:00Z"\n'
        + '  by: "kennis 0.2.0"\n'
        + "  content:\n    notes:\n      - source: notes/\n        files: {}\n"
    )
    path = a_pack_file(tmp_path, body)

    result = run.invoke(main, ["pack", "validate", str(path)])

    assert result.output.count("kennis pack update") == 1
    assert str(path) in result.output
    assert "2 files disagree" in result.output


def test_one_stale_file_is_reported_in_the_singular(run: CliRunner, tmp_path: Path):
    """Found by running the command rather than by a test: the noun was
    pluralised and the verb was not, so a single stale file read "1 file
    disagree"."""
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "one.md").write_text("Body.\n", encoding="utf-8")
    body = (
        HEADER
        + "corpus:\n  notes:\n    - source: notes/\n"
        + "generated:\n"
        + '  at: "2026-09-26T00:00:00Z"\n'
        + '  by: "kennis 0.2.0"\n'
        + "  content:\n    notes:\n      - source: notes/\n        files: {}\n"
    )

    result = run.invoke(main, ["pack", "validate", str(a_pack_file(tmp_path, body))])

    assert "1 file disagrees" in result.output


def test_a_version_refusal_does_not_suggest_editing_the_file(
    run: CliRunner, tmp_path: Path
):
    """Section 5 step 1: a pack needing a feature that does not exist has a
    different fix, and an author who edits the file has misread the message."""
    body = HEADER.replace(
        "  schema_version: 1", '  schema_version: 1\n  min_version: "99.0"'
    )

    result = run.invoke(main, ["pack", "validate", str(a_pack_file(tmp_path, body))])

    assert result.exit_code == 1
    assert "upgrade" in result.output
    assert "pack update" not in result.output


def test_an_unparseable_file_reports_the_field_and_does_not_traceback(
    run: CliRunner, tmp_path: Path
):
    body = (
        "kennis:\n  schema_version: not-a-number\n"
        "pack:\n  id: a\n  name: n\n  version: '1'\n"
    )

    result = run.invoke(main, ["pack", "validate", str(a_pack_file(tmp_path, body))])

    assert result.exit_code != 0
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "kennis.schema_version" in result.output


def test_a_path_that_is_not_there_is_refused_by_the_argument(
    run: CliRunner, tmp_path: Path
):
    """click checks it, so the engine's own `PackInvalid` for a missing file
    is a second line of defence for a caller that is not the command line."""
    result = run.invoke(main, ["pack", "validate", str(tmp_path / "absent.ken.yml")])

    assert result.exit_code != 0


# ---------------------------------------------------------------------------
# `pack install`
# ---------------------------------------------------------------------------


def test_add_installs_a_pack_into_the_corpus_store(
    run: CliRunner, corpus: Path, tmp_path: Path
):
    path = a_provider(tmp_path / "provider", run)

    result = run.invoke(main, ["pack", "install", str(path)])

    assert result.exit_code == 0, result.output
    assert "Installed" in result.output
    assert (corpus / "packs" / "boepie" / "notes" / "conventions.md").is_file()


def test_add_without_a_corpus_names_the_command_that_makes_one(
    run: CliRunner, isolated: Path
):
    """Checked before the engine is reached, so every command fails the same
    way rather than each discovering it somewhere different."""
    path = a_provider(isolated / "provider", run)

    result = run.invoke(main, ["pack", "install", str(path)])

    assert result.exit_code != 0
    assert "kennis corpus init" in result.output


def test_a_second_add_says_nothing_changed(
    run: CliRunner, corpus: Path, tmp_path: Path
):
    """A provider calls this on every run, so the common case is this one."""
    del corpus
    path = a_provider(tmp_path / "provider", run)
    run.invoke(main, ["pack", "install", str(path)])

    result = run.invoke(main, ["pack", "install", str(path)])

    assert result.exit_code == 0, result.output
    assert "Unchanged" in result.output


def test_a_damaged_store_is_repaired_and_says_so(
    run: CliRunner, corpus: Path, tmp_path: Path
):
    """`Repaired` rather than `Installed`: "your provider shipped something
    new" and "what was here was damaged" are different facts, and a reader
    seeing the second twice has something to investigate."""
    path = a_provider(tmp_path / "provider", run)
    run.invoke(main, ["pack", "install", str(path)])
    deleted_by_hand(corpus / "packs" / "boepie" / "notes" / "conventions.md")

    result = run.invoke(main, ["pack", "install", str(path)])

    assert "Repaired" in result.output
    assert (corpus / "packs" / "boepie" / "notes" / "conventions.md").is_file()


def test_add_does_not_name_a_command_that_does_not_exist(
    run: CliRunner, corpus: Path, tmp_path: Path
):
    """Rule 4.4 again. "Installed" implies the content is searchable and
    it is not, so the report says so - and it names both commands that
    change that, now that both exist and run as printed."""
    del corpus
    path = a_provider(tmp_path / "provider", run)

    result = run.invoke(main, ["pack", "install", str(path)])

    assert "arrive with a corpus sync" in result.output
    assert "kennis corpus sync" in result.output
    # This pack declares no context, so a project has nothing to read from
    # it and the project's command is not named (boepie's issue,
    # 2026-12-09); `test_pack_owned_notes` holds the case of one that does.
    assert "kennis context packs" not in result.output


def test_the_reminder_is_not_repeated_on_an_unchanged_add(
    run: CliRunner, corpus: Path, tmp_path: Path
):
    del corpus
    path = a_provider(tmp_path / "provider", run)
    run.invoke(main, ["pack", "install", str(path)])

    result = run.invoke(main, ["pack", "install", str(path)])

    assert result.exit_code == 0, result.output
    assert "arrive with a corpus sync" not in result.output


def test_a_pack_whose_digests_are_stale_installs_nothing(
    run: CliRunner, corpus: Path, tmp_path: Path
):
    """The installing side re-checks what `pack validate` checks, because
    nothing makes a provider run it."""
    path = a_provider(tmp_path / "provider", run)
    (tmp_path / "provider" / "notes" / "conventions.md").write_text(
        "Edited after the update.\n", encoding="utf-8"
    )

    result = run.invoke(main, ["pack", "install", str(path)])

    assert result.exit_code != 0
    assert not (corpus / "packs" / "boepie").exists()


def test_add_waits_while_the_corpus_is_held_and_then_installs(
    run: CliRunner, corpus: Path, tmp_path: Path
):
    """A provider's run asked for during another write waits for it (14b)
    rather than failing, so the provider does not have to retry."""
    path = a_provider(tmp_path / "provider", run)

    with held_for_a_moment(corpus) as hold:
        result = run.invoke(main, ["pack", "install", str(path)])
        finished = time.monotonic()

    assert result.exit_code == 0, result.output
    assert finished >= hold.released, "the command did not wait for the holder"
    assert (corpus / "packs" / "boepie").is_dir()


# ---------------------------------------------------------------------------
# list, status and remove. Milestone 7 unit 6.
# ---------------------------------------------------------------------------


def a_second_provider(root: Path, run: CliRunner, *, identifier: str) -> Path:
    """Another provider shipping the same documentation project.

    Two packs declaring one item is the state `pack status` exists to
    report, and it takes two providers to produce it.
    """
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{identifier}.ken.yml"
    path.write_text(
        HEADER.replace("id: boepie", f"id: {identifier}")
        + 'corpus:\n  docs:\n    - project: stimela\n      base_url: "https://x/latest/"\n',
        encoding="utf-8",
    )
    assert run.invoke(main, ["pack", "update", str(path)]).exit_code == 0
    return path


def test_list_names_every_installed_pack(run: CliRunner, corpus: Path, isolated: Path):
    path = a_provider(isolated / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0

    result = run.invoke(main, ["pack", "list"])

    assert result.exit_code == 0, result.output
    assert "boepie" in result.output
    assert "0.1.0" in result.output


def test_list_says_so_when_there_are_none(run: CliRunner, corpus: Path):
    result = run.invoke(main, ["pack", "list"])

    assert result.exit_code == 0, result.output
    assert "no packs installed" in result.output


def test_status_reports_when_a_pack_was_added(
    run: CliRunner, corpus: Path, isolated: Path
):
    path = a_provider(isolated / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0

    result = run.invoke(main, ["pack", "status"])

    assert result.exit_code == 0, result.output
    assert "boepie" in result.output
    assert "added " in result.output


def test_status_reports_an_overlap_and_names_the_owner(
    run: CliRunner, corpus: Path, isolated: Path
):
    """The line the design says must be persistent state rather than a
    sentence printed once inside an automated run."""
    first = a_second_provider(isolated / "one", run, identifier="alpha")
    second = a_second_provider(isolated / "two", run, identifier="beta")
    assert run.invoke(main, ["pack", "install", str(first)]).exit_code == 0
    assert run.invoke(main, ["pack", "install", str(second)]).exit_code == 0

    result = run.invoke(main, ["pack", "status"])

    assert result.exit_code == 0, result.output
    assert "stimela" in result.output
    assert "owns it" in result.output


def test_status_reports_a_store_that_does_not_verify(
    run: CliRunner, corpus: Path, isolated: Path
):
    path = a_provider(isolated / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0
    deleted_by_hand(corpus / "packs" / "boepie" / "notes" / "conventions.md")

    result = run.invoke(main, ["pack", "status"])

    assert result.exit_code == 0, result.output
    assert "not believed" in result.output


def test_uninstall_drops_the_pack_and_says_what_it_did_not_reach(
    run: CliRunner, corpus: Path, isolated: Path
):
    path = a_provider(isolated / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0

    result = run.invoke(main, ["pack", "uninstall", "boepie"])

    assert result.exit_code == 0, result.output
    assert "Uninstalled" in result.output
    assert "nothing this pack supplied has been removed" in result.output
    assert "kennis corpus sync" in result.output
    assert not (corpus / "packs" / "boepie").exists()


def test_uninstalling_a_pack_that_is_not_there_fails_with_the_command_to_run(
    run: CliRunner, corpus: Path
):
    result = run.invoke(main, ["pack", "uninstall", "nosuch"])

    assert result.exit_code != 0
    assert "nosuch" in result.output
    assert "kennis pack list" in result.output


def test_remove_waits_while_another_command_holds_the_corpus(
    run: CliRunner, corpus: Path, isolated: Path
):
    """A mutation, so it takes the lock every other mutation takes - and
    waits for it through the service rather than being refused (14b)."""
    path = a_provider(isolated / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0

    with held_for_a_moment(corpus) as hold:
        result = run.invoke(main, ["pack", "uninstall", "boepie"])
        finished = time.monotonic()

    assert result.exit_code == 0, result.output
    assert finished >= hold.released, "the command did not wait for the holder"
    assert not (corpus / "packs" / "boepie").exists()


def test_list_prints_the_same_holdings_line_the_mcp_block_does(
    run: CliRunner, corpus: Path, isolated: Path
):
    """Design section 11: what a user reads about their own machine and
    what a model is told about it are the same bytes, so they cannot
    drift. Both sides call `describe_holdings`."""
    root = isolated / "provider"
    (root / "notes").mkdir(parents=True, exist_ok=True)
    (root / "notes" / "conventions.md").write_text("Recipes.\n", encoding="utf-8")
    path = root / "p.ken.yml"
    path.write_text(
        "kennis:\n  schema_version: 1\n"
        'pack:\n  id: boepie\n  name: "stimela pipelines"\n'
        '  version: "0.1.0"\n  description: "Radio interferometry reduction."\n'
        "corpus:\n  notes:\n    - source: notes/\n",
        encoding="utf-8",
    )
    assert run.invoke(main, ["pack", "update", str(path)]).exit_code == 0
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0

    result = run.invoke(main, ["pack", "list"])

    assert result.exit_code == 0, result.output
    assert "stimela pipelines - Radio interferometry reduction." in result.output


def test_list_still_leads_with_the_id_and_the_version(
    run: CliRunner, corpus: Path, isolated: Path
):
    """The description is added beside what was there, not instead of it:
    the id is the column a reader copies out of and hands to `pack
    remove`, and the version answers how much of it there is."""
    path = a_provider(isolated / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0

    result = run.invoke(main, ["pack", "list"])

    assert "boepie" in result.output
    assert "0.1.0" in result.output
    assert "1 file" in result.output


def test_the_holdings_line_is_indented_past_the_id_column(
    run: CliRunner, corpus: Path, isolated: Path
):
    """A one-word pack name at the id column's indent is indistinguishable
    from another pack id, which is what running the command showed and no
    assertion about content could have."""
    path = a_provider(isolated / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0

    lines = [
        line
        for line in run.invoke(main, ["pack", "list"]).output.splitlines()
        if line.strip()
    ]

    identifier_line = next(line for line in lines if "boepie" in line)
    holding_line = next(line for line in lines if "stimela pipelines" in line)
    leading = len(holding_line) - len(holding_line.lstrip())
    assert leading > len(identifier_line) - len(identifier_line.lstrip())


# `pack list --json`. Milestone 10c, after #401 was reversed: boepie reads
# fields from a document rather than the id column of a layout for a person.


def test_list_as_json_is_one_document_the_model_validates(
    run: CliRunner, corpus: Path, isolated: Path
):
    path = a_provider(isolated / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0

    result = run.invoke(main, ["pack", "list", "--json"])

    assert result.exit_code == 0, result.output
    document = PackListDocument.model_validate_json(result.stdout)
    assert document.format_version == 1
    assert document.unreadable == []
    [listed] = document.packs
    assert listed.id == "boepie"
    assert listed.version == "0.1.0"
    assert listed.files == 1
    assert listed.verified is True
    assert listed.name == "stimela pipelines"
    assert listed.description is None


def test_list_as_json_says_what_a_hand_written_reader_would_expect(
    run: CliRunner, corpus: Path, isolated: Path
):
    """Read with `json.loads`, not the model: a test that only round-trips
    through `PackListDocument` agrees with itself whatever the field names
    are, and boepie does not import kennis. This is the hand-written
    statement of the contract (#373)."""
    path = a_provider(isolated / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0

    document = json.loads(run.invoke(main, ["pack", "list", "--json"]).stdout)

    assert document == {
        "format_version": 1,
        "packs": [
            {
                "id": "boepie",
                "version": "0.1.0",
                "files": 1,
                "verified": True,
                "name": "stimela pipelines",
                "description": None,
            }
        ],
        "unreadable": [],
    }


def test_list_as_json_with_nothing_installed_is_an_empty_list(
    run: CliRunner, corpus: Path
):
    result = run.invoke(main, ["pack", "list", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "format_version": 1,
        "packs": [],
        "unreadable": [],
    }


def test_list_as_json_names_an_unreadable_directory_and_prints_no_advice(
    run: CliRunner, corpus: Path, isolated: Path
):
    """The human listing follows an unreadable directory with `pack uninstall`
    advice. In the document it is a field, and stdout carries nothing else."""
    path = a_provider(isolated / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0
    (pack_root(corpus, "boepie") / STATE_FILENAME).unlink()

    result = run.invoke(main, ["pack", "list", "--json"])

    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert document["packs"] == []
    assert document["unreadable"] == ["boepie"]


def test_list_as_json_without_a_corpus_fails_on_stderr_and_leaves_stdout_empty(
    run: CliRunner, isolated: Path
):
    """No corpus is a failure, not an empty list: a provider has to tell
    "kennis cannot answer" from "kennis holds nothing". And the refusal is
    prose, so it must not reach the stream a parser reads."""
    result = run.invoke(main, ["pack", "list", "--json"])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "there is no kennis corpus" in result.stderr
    assert "kennis corpus init" in result.stderr


def test_list_as_json_is_printed_under_quiet(run: CliRunner, corpus: Path):
    """--quiet suppresses a report. The document is a payload, so it stays."""
    result = run.invoke(main, ["--quiet", "pack", "list", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["packs"] == []


def test_the_human_listing_prints_its_failure_where_every_command_does(
    run: CliRunner, isolated: Path
):
    """A failure that ends a command is on stderr for every command
    (boepie's issue, 2026-12-09), so the ordinary listing's is where the
    document's is. Runs after a --json invocation in the same process,
    because the reroute is module state in `display`, and its stdout must
    still be its own."""
    run.invoke(main, ["pack", "list", "--json"])

    result = run.invoke(main, ["pack", "list"])

    assert result.exit_code == 1
    assert "there is no kennis corpus" in result.stderr
    assert result.stdout == ""


@pytest.mark.service
def test_list_as_json_from_a_real_process_is_parseable(
    run: CliRunner, corpus: Path, isolated: Path
):
    """rich's console is bound to the real stdout, and the runner replaces
    it. Only a real pipe says whether a long line is wrapped, styled or
    marked up on the way out. The description is longer than the twenty
    columns and has spaces in it: rich wraps at a space, so a string that
    fits on a line of its own is moved whole, every break lands between two
    tokens, and the wrapped document is still valid JSON. The pack name
    alone (19 characters) passed with wrapping switched on (#352)."""
    root = isolated / "provider"
    (root / "notes").mkdir(parents=True)
    (root / "notes" / "conventions.md").write_text("Recipes.\n", encoding="utf-8")
    path = root / "p.ken.yml"
    path.write_text(
        HEADER + '  description: "Radio interferometry reduction."\n'
        "corpus:\n  notes:\n    - source: notes/\n",
        encoding="utf-8",
    )
    assert run.invoke(main, ["pack", "update", str(path)]).exit_code == 0
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0

    # A real command reaches a real service (14c), so the service is
    # stopped here whatever the assertions say.
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "kennis.cli", "pack", "list", "--json"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            env={**os.environ, "COLUMNS": "20"},
            check=False,
        )
    finally:
        subprocess.run(
            [sys.executable, "-m", "kennis.cli", "service", "stop"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
            check=False,
        )

    assert completed.returncode == 0, completed.stderr
    [listed] = json.loads(completed.stdout)["packs"]
    assert listed["description"] == "Radio interferometry reduction."


def test_a_digest_problem_keeps_its_remedy_when_only_errors_are_shown(
    run: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """`terminal.messages = "errors"` hides advice, not the way out of a
    failure: the remedy is printed by `display.remedy`."""
    monkeypatch.setenv("KENNIS_TERMINAL_MESSAGES", "errors")
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "one.md").write_text("Body.\n", encoding="utf-8")
    body = (
        HEADER
        + "corpus:\n  notes:\n    - source: notes/\n"
        + "generated:\n"
        + '  at: "2026-09-26T00:00:00Z"\n'
        + '  by: "kennis 0.2.0"\n'
        + "  content:\n    notes:\n      - source: notes/\n        files: {}\n"
    )
    path = a_pack_file(tmp_path, body)

    result = run.invoke(main, ["pack", "validate", str(path)])

    assert "error:" in result.output
    assert "kennis pack update" in result.output


def test_a_version_refusal_keeps_its_remedy_when_only_errors_are_shown(
    run: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("KENNIS_TERMINAL_MESSAGES", "errors")
    body = HEADER.replace(
        "  schema_version: 1", '  schema_version: 1\n  min_version: "99.0"'
    )

    result = run.invoke(main, ["pack", "validate", str(a_pack_file(tmp_path, body))])

    assert "uv tool upgrade kennis" in result.output
