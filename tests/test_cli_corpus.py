"""The commands that read a corpus, and the one that makes one.

The plan asks that every command be exercised through the engine in one test
and through the command line in another, and that they agree. These are the
command-line half: what a person sees, and what the exit status says.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from held import held_for_a_moment
from kennis.cli.__main__ import main


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A corpus, a config and a log, all of them this test's own."""
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    return tmp_path / "corpus"


@pytest.fixture
def run() -> CliRunner:
    return CliRunner()


def initialised(run: CliRunner) -> None:
    result = run.invoke(main, ["corpus", "init"])
    assert result.exit_code == 0, result.output


def a_source(corpus: Path, name: str = "trees.md", body: str = "Body.") -> Path:
    """A file outside the corpus, for `corpus add` to take.

    Beside the corpus rather than in it: `add` converts and files it, which
    is the supported route in, and the route whose commit lands before the
    index is built.
    """
    path = corpus.parent / "sources" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {name.removesuffix('.md')}\n\n{body}\n", encoding="utf-8")
    return path


def a_note(corpus: Path, name: str, body: str = "Body.") -> Path:
    """A note written as kennis writes one.

    `source` is required by the schema, so a fixture that omits it produces
    a document the lenient reader reports and the strict one refuses - which
    is a different test from the one most of these are.
    """
    path = corpus / "notes" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\n"
        f"id: {name[:10].replace('.', 'x').ljust(10, 'a')}\n"
        f"title: {name}\n"
        f"owner: user\n"
        f"source:\n"
        f"  from: 'path:/tmp/{name}'\n"
        f"  via: verbatim\n"
        f"  format: markdown\n"
        f"---\n\n# {name}\n\n{body}\n",
        encoding="utf-8",
    )
    return path


def committed(corpus: Path) -> None:
    """Record what is on disk, so a later edit reads as an edit rather than
    as a file kennis has never seen."""
    from kennis.engine.history.repository import Repository

    Repository(corpus).commit("add", scope="notes", summary="added by a test")


# ---------------------------------------------------------------------------
# init
# ---------------------------------------------------------------------------


def test_init_creates_a_corpus(run: CliRunner, isolated: Path):
    result = run.invoke(main, ["corpus", "init"])

    assert result.exit_code == 0
    assert (isolated / ".git").is_dir()
    assert (isolated / "notes").is_dir()


def test_init_says_where_the_corpus_is(run: CliRunner, isolated: Path):
    result = run.invoke(main, ["corpus", "init"])

    assert str(isolated) in result.output


def test_init_twice_fails_with_a_message_rather_than_a_traceback(run: CliRunner):
    initialised(run)

    result = run.invoke(main, ["corpus", "init"])

    assert result.exit_code != 0
    assert "Traceback" not in result.output
    assert "already" in result.output


def test_init_without_git_fails_and_leaves_nothing(
    run: CliRunner, isolated: Path, monkeypatch: pytest.MonkeyPatch
):
    """The plan's first test for milestone 4, now reachable from a terminal."""
    monkeypatch.setattr("shutil.which", lambda _name: None)

    result = run.invoke(main, ["corpus", "init"])

    assert result.exit_code != 0
    assert not isolated.exists()
    assert "git" in result.output


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def test_status_on_a_fresh_corpus_reports_it_is_empty(run: CliRunner):
    initialised(run)

    result = run.invoke(main, ["corpus", "status"])

    assert result.exit_code == 0
    assert "0" in result.output


def test_status_counts_documents_per_collection(run: CliRunner, isolated: Path):
    initialised(run)
    a_note(isolated, "one.md")
    a_note(isolated, "two.md")

    result = run.invoke(main, ["corpus", "status"])

    assert "notes" in result.output
    assert "2" in result.output


def test_status_survives_a_document_it_cannot_read(run: CliRunner, isolated: Path):
    """Concern #21. `DocumentInvalid` names this command as its resolution,
    so it must be written against the lenient reader - or it dies on exactly
    the corpus it exists to diagnose."""
    initialised(run)
    a_note(isolated, "good.md")
    (isolated / "notes" / "broken.md").write_text(
        "---\n: : not yaml : :\n---\n\nBody.\n", encoding="utf-8"
    )

    result = run.invoke(main, ["corpus", "status"])

    assert result.exit_code == 0, result.output
    assert "broken.md" in result.output


def test_status_reports_a_change_made_outside_kennis(run: CliRunner, isolated: Path):
    initialised(run)
    note = a_note(isolated, "one.md")
    committed(isolated)
    note.write_text(note.read_text(encoding="utf-8") + "\nEdited.\n", encoding="utf-8")

    result = run.invoke(main, ["corpus", "status"])

    assert "outside kennis" in result.output


def test_status_on_a_corpus_that_does_not_exist_says_how_to_make_one(
    run: CliRunner,
):
    result = run.invoke(main, ["corpus", "status"])

    assert result.exit_code != 0
    assert "corpus init" in result.output
    assert "Traceback" not in result.output


def test_status_says_there_is_no_index_yet_rather_than_failing(
    run: CliRunner, isolated: Path
):
    """A corpus holding documents and no index. That is not an error and must
    not read like one - it is the state every corpus is in between its first
    `corpus add` and its first `corpus index`, and the answer is the command
    that changes it."""
    initialised(run)
    a_note(isolated, "trees.md")

    result = run.invoke(main, ["corpus", "status"])

    assert result.exit_code == 0
    assert "no index yet" in result.output
    assert "kennis corpus index" in result.output


def test_status_names_the_command_that_refreshes_a_stale_index(
    run: CliRunner, isolated: Path
):
    """An index reported as stale used to be left without a command. The
    project rule is that an error names what resolves it, and a warning a
    reader can act on is no different - they were told something was wrong
    and not what to type. Concern #244."""
    initialised(run)
    # Two things this route avoids. A hand-written document is committed by
    # the *index* command, after `build_index` recorded the head it was
    # built from, so it reads as "not yet indexed" even though it was
    # (concern #245). And a hand-*edited* one is an out-of-band change,
    # which `status` already ends by naming a remedy for - so the hint would
    # appear whether or not the freshness line carried one, and the test
    # would pass with its subject removed. Removing a document through
    # kennis leaves the index stale and the working tree clean.
    for name in ("trees.md", "rivers.md"):
        added = run.invoke(main, ["corpus", "add", "-n", str(a_source(isolated, name))])
        assert added.exit_code == 0, added.output
    assert run.invoke(main, ["corpus", "index"]).exit_code == 0
    removed = run.invoke(main, ["corpus", "remove", "trees", "--yes"])
    assert removed.exit_code == 0, removed.output

    result = run.invoke(main, ["corpus", "status"])

    assert result.exit_code == 0, result.output
    assert "stale" in result.output
    assert "kennis corpus index" in result.output


def test_status_names_the_command_when_documents_are_not_yet_indexed(
    run: CliRunner, isolated: Path
):
    """A missing document is not a fault - the index holds less
    rather than something false - but it is still something to act
    on, so it carries the command and is not printed as good news.

    The sentence used to say "in step, with 1 document not yet
    indexed", which reads as a contradiction: in step is what a
    reader understands as synchronised. Concern #345."""
    initialised(run)
    assert (
        run.invoke(main, ["corpus", "add", "-n", str(a_source(isolated))]).exit_code
        == 0
    )
    assert run.invoke(main, ["corpus", "index"]).exit_code == 0
    assert (
        run.invoke(
            main, ["corpus", "add", "-n", str(a_source(isolated, "rivers.md"))]
        ).exit_code
        == 0
    )

    result = run.invoke(main, ["corpus", "status"])

    assert result.exit_code == 0, result.output
    assert "is missing 1 document" in result.output
    assert "nothing in it is out of date" in result.output
    assert "kennis corpus index" in result.output


def test_status_says_nothing_to_do_when_every_index_is_current(
    run: CliRunner, isolated: Path
):
    initialised(run)
    assert (
        run.invoke(main, ["corpus", "add", "-n", str(a_source(isolated))]).exit_code
        == 0
    )
    assert run.invoke(main, ["corpus", "index"]).exit_code == 0

    result = run.invoke(main, ["corpus", "status"])

    assert result.exit_code == 0, result.output
    assert "up to date" in result.output
    assert "kennis corpus index" not in result.output


def test_status_on_an_empty_corpus_does_not_mention_the_index(run: CliRunner):
    """The next step there is to add documents, not to index nothing. Saying
    both would make the one that matters harder to see."""
    initialised(run)

    result = run.invoke(main, ["corpus", "status"])

    assert result.exit_code == 0
    assert "no index" not in result.output


# ---------------------------------------------------------------------------
# list and tree
# ---------------------------------------------------------------------------


def test_list_names_every_document(run: CliRunner, isolated: Path):
    initialised(run)
    a_note(isolated, "one.md")
    a_note(isolated, "two.md")

    result = run.invoke(main, ["corpus", "list"])

    assert result.exit_code == 0
    assert "one.md" in result.output
    assert "two.md" in result.output


def test_list_can_be_restricted_to_one_collection(run: CliRunner, isolated: Path):
    initialised(run)
    a_note(isolated, "one.md")

    result = run.invoke(main, ["corpus", "list", "--collection", "literature"])

    assert result.exit_code == 0
    assert "one.md" not in result.output


def test_list_of_an_empty_collection_says_so(run: CliRunner):
    initialised(run)

    result = run.invoke(main, ["corpus", "list"])

    assert result.exit_code == 0
    assert "no documents" in result.output.lower()


def test_tree_shows_the_groups(run: CliRunner, isolated: Path):
    initialised(run)
    grouped = isolated / "notes" / "calibration"
    grouped.mkdir(parents=True)
    a_note(grouped.parent, "loose.md")
    (grouped / "gains.md").write_text(
        "---\nid: gainsaaaaa\ntitle: Gains\nowner: user\n---\n\n# Gains\n",
        encoding="utf-8",
    )

    result = run.invoke(main, ["corpus", "tree"])

    assert result.exit_code == 0
    assert "calibration" in result.output


def test_tree_names_each_document_by_its_identifier(run: CliRunner, isolated: Path):
    """Every other command takes an identifier, so the one view of the whole
    corpus must be one something can be done from. Concern #188."""
    initialised(run)
    a_note(isolated, "one.md")

    result = run.invoke(main, ["corpus", "tree"])

    assert result.exit_code == 0
    line = next(line for line in result.output.splitlines() if "one.md" in line)
    assert "onexmdaaaa" in line


def test_tree_shows_a_document_it_cannot_read(run: CliRunner, isolated: Path):
    """A tree is a picture of what is on disk. A document with broken
    frontmatter is on disk, and omitting it is how a corpus comes to hold a
    file nobody knows about."""
    initialised(run)
    broken = isolated / "notes" / "broken.md"
    broken.write_text("---\nnot: valid\n---\n\n# Broken\n", encoding="utf-8")

    result = run.invoke(main, ["corpus", "tree"])

    assert result.exit_code == 0
    assert "broken.md" in result.output


def test_tree_shows_a_wrapped_document_as_one_line(run: CliRunner, isolated: Path):
    """A document with assets is a directory holding `content.md`. It is one
    document, and walking into it would put `content.md` under every title
    that happens to have a figure in it."""
    initialised(run)
    wrapper = isolated / "notes" / "Wrapped"
    (wrapper / "images").mkdir(parents=True)
    (wrapper / "images" / "figure.png").write_bytes(b"")
    (wrapper / "content.md").write_text(
        "---\nid: wrappedaaa\ntitle: Wrapped\nowner: user\n"
        "source:\n  from: 'path:x'\n  via: verbatim\n  format: markdown\n"
        "---\n\n# Wrapped\n",
        encoding="utf-8",
    )

    result = run.invoke(main, ["corpus", "tree"])

    assert result.exit_code == 0, result.output
    assert "content.md" not in result.output
    assert "figure.png" not in result.output
    line = next(line for line in result.output.splitlines() if "Wrapped" in line)
    assert "wrappedaaa" in line


def test_tree_distinguishes_a_group_from_a_document(run: CliRunner, isolated: Path):
    """Brian: groups should not look the same as the leaf nodes. A trailing
    slash is the whole of the current difference. Concern #193."""
    initialised(run)
    grouped = isolated / "notes" / "calibration"
    grouped.mkdir(parents=True)
    (grouped / "gains.md").write_text(
        "---\nid: gainsaaaaa\ntitle: Gains\nowner: user\n"
        "source:\n  from: 'path:x'\n  via: verbatim\n  format: markdown\n"
        "---\n\n# Gains\n",
        encoding="utf-8",
    )

    result = run.invoke(main, ["corpus", "tree"])

    assert result.exit_code == 0
    group_line = next(
        line for line in result.output.splitlines() if "calibration" in line
    )
    document_line = next(
        line for line in result.output.splitlines() if "gains.md" in line
    )
    # A group carries no identifier, because nothing addresses one; a
    # document carries its own.
    assert "gainsaaaaa" not in group_line
    assert "gainsaaaaa" in document_line
    assert group_line.strip().endswith("/")


# ---------------------------------------------------------------------------
# Output discipline
# ---------------------------------------------------------------------------


def test_colour_disappears_when_output_is_not_a_terminal(
    run: CliRunner, isolated: Path
):
    """The plan names this. `CliRunner` captures rather than attaching a
    terminal, so any escape sequence here would reach a pipe or a file."""
    initialised(run)
    a_note(isolated, "one.md")

    result = run.invoke(main, ["corpus", "list"])

    assert "\x1b[" not in result.output


def test_quiet_prints_nothing_on_success(run: CliRunner, isolated: Path):
    initialised(run)
    a_note(isolated, "one.md")

    result = run.invoke(main, ["--quiet", "corpus", "status"])

    assert result.exit_code == 0
    assert result.output.strip() == ""


def test_a_command_writes_its_events_to_the_log(run: CliRunner, tmp_path: Path):
    """The report says what happened; the log says why and with what."""
    initialised(run)

    log = tmp_path / "state" / "kennis.log"
    assert log.is_file()
    assert "init" in log.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# `corpus sync` and `copy`. Milestone 7 unit 7, and 14g (#514).
# ---------------------------------------------------------------------------


def a_notes_pack(
    root: Path, run: CliRunner, *, files: dict[str, str] | None = None
) -> Path:
    """A pack shipping notes, rebuilt from scratch so a second call with
    fewer files really ships fewer."""
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    for relative, text in (files or {"notes/one.md": "One.\n"}).items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    path = root / "boepie.ken.yml"
    path.write_text(
        "kennis:\n  schema_version: 1\n"
        'pack:\n  id: boepie\n  name: n\n  version: "1.0.0"\n'
        "corpus:\n  notes:\n    - source: notes/\n",
        encoding="utf-8",
    )
    assert run.invoke(main, ["pack", "update", str(path)]).exit_code == 0
    return path


def sole_id(run: CliRunner) -> str:
    result = run.invoke(main, ["corpus", "list", "--collection", "notes"])
    assert result.exit_code == 0, result.output
    lines = [line for line in result.output.splitlines() if line.strip()]
    assert len(lines) == 1, result.output
    return lines[0].split()[0]


def test_sync_writes_a_packs_notes_into_the_corpus(
    run: CliRunner, isolated: Path, tmp_path: Path
):
    initialised(run)
    path = a_notes_pack(tmp_path / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0

    result = run.invoke(main, ["corpus", "sync"])

    assert result.exit_code == 0, result.output
    assert "added by boepie" in result.output
    assert run.invoke(main, ["corpus", "list"]).output.strip() != ""


def test_sync_records_one_commit_naming_what_it_did(
    run: CliRunner, isolated: Path, tmp_path: Path
):
    """The corpus is kennis's own repository, so a sync is history."""
    del isolated
    initialised(run)
    path = a_notes_pack(tmp_path / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0
    assert run.invoke(main, ["corpus", "sync"]).exit_code == 0

    history = run.invoke(main, ["corpus", "history"])

    # A sync converges every collection, and said `notes` when it had
    # deleted papers and docs pages (Brian's corpus, 2026-10-16).
    assert "sync(corpus)" in history.output
    assert "1 write" in history.output


def test_sync_names_each_document_where_it_is(
    run: CliRunner, isolated: Path, tmp_path: Path
):
    initialised(run)
    path = a_notes_pack(tmp_path / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0

    synced = run.invoke(main, ["corpus", "sync"])

    assert synced.exit_code == 0, synced.output
    placed = [
        path.relative_to(isolated).as_posix()
        for path in (isolated / "notes").rglob("*.md")
    ]
    assert len(placed) == 1
    assert f"{placed[0]}: " in synced.output


def test_a_sync_that_changed_nothing_adds_no_commit(
    run: CliRunner, isolated: Path, tmp_path: Path
):
    """An empty commit would fill history with noise."""
    del isolated
    initialised(run)
    path = a_notes_pack(tmp_path / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0
    assert run.invoke(main, ["corpus", "sync"]).exit_code == 0
    before = run.invoke(main, ["corpus", "history"]).output.count("\n")

    assert run.invoke(main, ["corpus", "sync"]).exit_code == 0

    assert run.invoke(main, ["corpus", "history"]).output.count("\n") == before


def test_sync_names_the_index_command_when_something_changed(
    run: CliRunner, isolated: Path, tmp_path: Path
):
    del isolated
    initialised(run)
    path = a_notes_pack(tmp_path / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0

    result = run.invoke(main, ["corpus", "sync"])

    assert "kennis corpus index" in result.output


def test_a_synced_note_is_searchable_after_indexing(
    run: CliRunner, isolated: Path, tmp_path: Path
):
    """The crossing test the plan singles out: a document written by one
    path must be visible to the indexer."""
    del isolated
    initialised(run)
    path = a_notes_pack(
        tmp_path / "provider",
        run,
        files={"notes/one.md": "Calibration runs in four-minute chunks.\n"},
    )
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0
    assert run.invoke(main, ["corpus", "sync"]).exit_code == 0
    assert run.invoke(main, ["corpus", "index"]).exit_code == 0

    result = run.invoke(main, ["search", "four-minute chunks"])

    assert result.exit_code == 0, result.output
    assert "four-minute chunks" in result.output


def test_an_edited_document_is_kept_as_a_note_and_named_by_both_ids(
    run: CliRunner, isolated: Path, tmp_path: Path
):
    """The edit becomes a note of the person's and the pack's text is put
    back (#514). The handle is the only way to address a corpus document,
    so the report names both identifiers rather than sending the reader to
    look them up."""
    initialised(run)
    provider = tmp_path / "provider"
    path = a_notes_pack(provider, run, files={"notes/one.md": "First.\n"})
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0
    assert run.invoke(main, ["corpus", "sync"]).exit_code == 0
    document_id = sole_id(run)
    written = next((isolated / "notes").rglob("*.md"))
    written.chmod(0o644)
    written.write_text(
        written.read_text().replace("First.", "Mine now."), encoding="utf-8"
    )

    path = a_notes_pack(provider, run, files={"notes/one.md": "Second.\n"})
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0
    result = run.invoke(main, ["corpus", "sync"])

    assert result.exit_code == 0, result.output
    (copy_line,) = [
        line for line in result.output.splitlines() if "your edit is now" in line
    ]
    assert document_id in copy_line
    copy_id = copy_line.rsplit(" ", 1)[-1]
    assert copy_id != document_id
    shown = run.invoke(main, ["read", copy_id])
    assert "Mine now." in shown.output


def test_corpus_copy_names_the_new_note(run: CliRunner, isolated: Path, tmp_path: Path):
    del isolated
    initialised(run)
    path = a_notes_pack(tmp_path / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0
    assert run.invoke(main, ["corpus", "sync"]).exit_code == 0
    document_id = sole_id(run)

    copied = run.invoke(main, ["corpus", "copy", document_id])

    assert copied.exit_code == 0, copied.output
    copy_id = copied.output.splitlines()[0].rsplit(" ", 1)[-1]
    assert copy_id != document_id
    assert run.invoke(main, ["read", copy_id]).exit_code == 0


def test_sync_waits_while_another_writer_holds_the_corpus(
    run: CliRunner, isolated: Path, tmp_path: Path
):
    """Waits rather than being refused (14b), and then does its work."""
    initialised(run)
    path = a_notes_pack(tmp_path / "provider", run)
    assert run.invoke(main, ["pack", "install", str(path)]).exit_code == 0

    with held_for_a_moment(isolated) as hold:
        result = run.invoke(main, ["corpus", "sync"])
        finished = time.monotonic()

    assert result.exit_code == 0, result.output
    assert finished >= hold.released, "the command did not wait for the holder"
    assert "Synchronised" in result.output


def test_list_names_a_document_by_its_place_in_the_corpus(
    run: CliRunner, isolated: Path
):
    """Brian's trial (2026-11-26): a paper that keeps its figures is a folder
    holding `content.md`, and `list` printed `content.md` for every one."""
    initialised(run)
    wrapper = isolated / "notes" / "calibration" / "Wrapped"
    (wrapper / "images").mkdir(parents=True)
    (wrapper / "content.md").write_text(
        "---\nid: wrappedaaa\ntitle: Wrapped\nowner: user\n"
        "source:\n  from: 'path:x'\n  via: verbatim\n  format: markdown\n"
        "---\n\n# Wrapped\n",
        encoding="utf-8",
    )
    a_note(isolated, "one.md")

    result = run.invoke(main, ["corpus", "list"])

    assert result.exit_code == 0, result.output
    assert "content.md" not in result.output
    rows = {
        line.split()[0]: line.split(None, 1)[1] for line in result.output.splitlines()
    }
    assert rows["wrappedaaa"] == "notes/calibration/Wrapped"
    assert any(place == "notes/one.md" for place in rows.values())


# ---------------------------------------------------------------------------
# What an add exits with (Brian's trial, 2026-11-26)
# ---------------------------------------------------------------------------


def test_an_add_that_was_refused_exits_non_zero(run: CliRunner, isolated: Path):
    initialised(run)

    result = run.invoke(main, ["corpus", "add", "-n", str(isolated.parent / "nope.md")])

    assert "!" in result.output
    assert result.exit_code == 1, result.output


def test_an_add_of_what_is_already_held_exits_zero(run: CliRunner, isolated: Path):
    initialised(run)
    source = a_source(isolated)
    assert run.invoke(main, ["corpus", "add", "-n", str(source)]).exit_code == 0

    again = run.invoke(main, ["corpus", "add", "-n", str(source)])

    assert "=" in again.output
    assert again.exit_code == 0, again.output


def test_an_add_with_one_refusal_among_several_exits_non_zero_and_adds_the_rest(
    run: CliRunner, isolated: Path
):
    """As `cp a b c` does when one of them is missing."""
    initialised(run)
    source = a_source(isolated)

    result = run.invoke(
        main, ["corpus", "add", "-n", str(source), str(isolated.parent / "nope.md")]
    )

    assert result.exit_code == 1, result.output
    assert "Added 1 document" in result.output


def test_tree_marks_a_document_the_index_does_not_have_as_it_stands(
    run: CliRunner, isolated: Path, monkeypatch: pytest.MonkeyPatch
):
    """Trial 5.4 (#725): the window's tree marks a changed note M and an
    unindexed one U; `kennis corpus tree` drew neither, from the same
    `document_marks`. The letters are written here by hand (#373)."""
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    initialised(run)
    for text in ("Kept as indexed.", "Edited after indexing."):
        assert run.invoke(main, ["remember", "--no-index", text]).exit_code == 0
    assert run.invoke(main, ["corpus", "index"]).exit_code == 0
    assert run.invoke(main, ["remember", "--no-index", "Never indexed."]).exit_code == 0
    edited = next((isolated / "notes").glob("Edited after indexing*.md"))
    edited.write_text(
        edited.read_text(encoding="utf-8") + "\nA line typed by hand.\n",
        encoding="utf-8",
    )

    result = run.invoke(main, ["corpus", "tree", "--collection", "notes"])

    assert result.exit_code == 0, result.output
    marked = {
        line.split(None, 1)[1].rsplit("  ", 1)[0].strip(): line.split()[-1]
        for line in result.output.splitlines()
        if ".md" in line and line.split()[-1] in {"M", "U"}
    }
    assert marked == {
        "Edited after indexing.md": "M",
        "Never indexed.md": "U",
    }, result.output
    assert "kennis corpus index" in result.output


def test_read_ends_the_document_with_one_newline(run: CliRunner, isolated: Path):
    """Trial 4.3 (#726): `kennis read` stripped the document's last newline,
    so the shell's prompt, or the next command's output, landed on the
    document's last line, and a redirect wrote a file with no final
    newline."""
    initialised(run)
    a_note(isolated, "one.md", body="First line.\n\nLast line.\n\n\n")

    result = run.invoke(main, ["read", "onexmdaaaa"])

    assert result.exit_code == 0, result.output
    assert result.stdout.endswith("Last line.\n"), repr(result.stdout[-30:])
