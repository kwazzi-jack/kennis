"""The add path for notes: identifiers in, documents on disk.

The order of work is the design here, and most of these tests assert it: the
collection is walked once, checksums settle duplicates before anything is
converted, and what survives is converted in runs rather than one at a time.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from kennis.engine.corpus.add import AddOptions, add_notes
from kennis.engine.corpus.collection import Collection
from kennis.engine.corpus.converters import ConversionBatch
from kennis.engine.errors import ConversionFailed, ConverterRefused, InputError
from kennis.engine.events import (
    Diagnostic,
    DocumentSkipped,
    ItemFinished,
    ItemStarted,
    OperationFinished,
    Outcome,
    Progress,
    Recorder,
    TitleDotStripped,
)
from kennis.engine.refusals import NothingConverted, Quoted, SameContent


class CountingConverter:
    """A converter that records every batch it was handed.

    Counting calls is how "the duplicate is detected before any conversion
    runs" is asserted: a timing measurement would be a proxy, the call count
    is the property itself.
    """

    name = "counting"
    variant = ""
    formats = frozenset({"pdf", "docx", "pptx", "xlsx"})

    def __init__(self, failing: frozenset[str] = frozenset()) -> None:
        self.runs: list[tuple[Path, ...]] = []
        self.failing = failing

    @property
    def converted_paths(self) -> list[Path]:
        return [path for run in self.runs for path in run]

    def is_available(self) -> bool:
        return True

    def install_hint(self) -> str:
        return "install the counting converter"

    def convert(self, paths: Sequence[Path]) -> ConversionBatch:
        self.runs.append(tuple(paths))
        return ConversionBatch(
            markdown={
                path: f"# {path.stem}\n\nConverted.\n"
                for path in paths
                if path.name not in self.failing
            },
            failure_reason="one document was unreadable" if self.failing else None,
        )


@pytest.fixture
def notes(tmp_path: Path) -> Collection:
    return Collection(root=tmp_path / "corpus", name="notes")


def a_note_file(path: Path, text: str = "# A note\n\nBody.\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def a_pdf(path: Path, body: bytes = b"%PDF-1.7\nfake\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return path


# ---------------------------------------------------------------------------
# Adding
# ---------------------------------------------------------------------------


def test_a_note_is_written_and_then_found(notes: Collection, tmp_path: Path):
    path = a_note_file(tmp_path / "A note.md")

    report = add_notes(notes, [str(path)])

    assert [outcome.outcome for outcome in report.outcomes] == [Outcome.ADDED]
    document = notes.resolve(report.outcomes[0].document_id or "")
    assert document.body == "# A note\n\nBody.\n"
    assert document.frontmatter.title == "A note"


def test_a_note_is_owned_by_the_user(notes: Collection, tmp_path: Path):
    add_notes(notes, [str(a_note_file(tmp_path / "A note.md"))])

    assert notes.contents().documents[0].frontmatter.owner == "user"


def test_a_note_records_where_it_came_from(notes: Collection, tmp_path: Path):
    path = a_note_file(tmp_path / "A note.md")

    add_notes(notes, [str(path)])

    source = notes.contents().documents[0].frontmatter.source
    # `path:` and not a bare path: the scheme is what the recoverability
    # table in design section 4 reads.
    assert source.origin == f"path:{path}"
    assert source.via == "verbatim"
    assert source.format == "markdown"
    assert source.sha256


def test_a_notes_identifier_is_minted_not_derived(notes: Collection, tmp_path: Path):
    """Notes have no natural key by definition, which is exactly why they are
    safe to mint randomly. An absent `id_from` is how a reader tells the two
    apart."""
    add_notes(notes, [str(a_note_file(tmp_path / "A note.md"))])

    assert notes.contents().documents[0].frontmatter.id_from is None


def test_two_notes_in_one_batch_get_different_identifiers(
    notes: Collection, tmp_path: Path
):
    """Every write updates the uniqueness record in place, so the second
    document in a batch sees the first."""
    first = a_note_file(tmp_path / "first.md", "# First\n")
    second = a_note_file(tmp_path / "second.md", "# Second\n")

    report = add_notes(notes, [str(first), str(second)])

    identifiers = {outcome.document_id for outcome in report.outcomes}
    assert len(identifiers) == 2


def test_two_notes_of_the_same_title_do_not_overwrite_each_other(
    notes: Collection, tmp_path: Path
):
    first = a_note_file(tmp_path / "one" / "n.md", "# Same\n\nFirst.\n")
    second = a_note_file(tmp_path / "two" / "n.md", "# Same\n\nSecond.\n")

    add_notes(notes, [str(first), str(second)])

    assert len(notes.contents().documents) == 2


def test_a_title_may_be_given_rather_than_taken_from_the_source(
    notes: Collection, tmp_path: Path
):
    path = a_note_file(tmp_path / "A note.md")

    add_notes(notes, [str(path)], AddOptions(title="A better title"))

    assert notes.contents().documents[0].frontmatter.title == "A better title"


def test_a_source_with_no_heading_is_titled_after_its_file(
    notes: Collection, tmp_path: Path
):
    path = a_note_file(tmp_path / "no-heading.md", "Just a body.\n")

    add_notes(notes, [str(path)])

    assert notes.contents().documents[0].frontmatter.title == "no-heading"


def test_kept_originals_become_assets_of_the_document(
    notes: Collection, tmp_path: Path
):
    path = a_note_file(tmp_path / "A note.md")

    add_notes(notes, [str(path)], AddOptions(keep_original=True))

    document = notes.contents().documents[0]
    assert document.wrapper_dir is not None
    assert (document.wrapper_dir / "A note.md").read_bytes() == path.read_bytes()
    assert document.frontmatter.source.original == "A note.md"


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

# A JPEG's first bytes: not valid UTF-8, so nothing that reads the stored
# file as text can pass by accident.
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01"
FIGURE = "0123456789abcdef.jpg"


class FigureConverter(CountingConverter):
    """A converter whose documents each link one image, except those named
    in `plain`, which link none - a paper with no figure."""

    def __init__(self, plain: frozenset[str] = frozenset()) -> None:
        super().__init__()
        self.plain = plain

    def convert(self, paths: Sequence[Path]) -> ConversionBatch:
        self.runs.append(tuple(paths))
        figured = [path for path in paths if path.name not in self.plain]
        return ConversionBatch(
            markdown={
                path: f"# {path.stem}\n\n![]({FIGURE})  \nFigure 1. A caption.\n"
                if path in figured
                else f"# {path.stem}\n\nNo figure.\n"
                for path in paths
            },
            images={path: {FIGURE: JPEG} for path in figured},
        )


def test_a_converted_document_keeps_the_images_it_links(
    notes: Collection, tmp_path: Path
) -> None:
    """What #134 found missing: the stored markdown linked five images and
    the corpus held the `.md` file alone."""
    path = a_pdf(tmp_path / "paper.pdf")

    add_notes(notes, [str(path)], converter=FigureConverter())

    document = notes.contents().documents[0]
    assert document.wrapper_dir is not None
    assert document.md_path == document.wrapper_dir / "content.md"
    assert (document.wrapper_dir / FIGURE).read_bytes() == JPEG
    assert f"![]({FIGURE})" in document.body


def test_the_images_are_the_only_assets_when_the_original_is_not_kept(
    notes: Collection, tmp_path: Path
) -> None:
    path = a_pdf(tmp_path / "paper.pdf")

    add_notes(notes, [str(path)], converter=FigureConverter())

    document = notes.contents().documents[0]
    assert document.wrapper_dir is not None
    assert sorted(child.name for child in document.wrapper_dir.iterdir()) == [
        FIGURE,
        "content.md",
    ]
    assert document.frontmatter.source.original is None


def test_a_converted_document_that_links_no_image_stays_a_single_file(
    notes: Collection, tmp_path: Path
) -> None:
    """Brian, 2026-11-10 (#644): a directory only when there is something
    to put in it, so a paper without figures is what every document was."""
    path = a_pdf(tmp_path / "paper.pdf")

    add_notes(
        notes, [str(path)], converter=FigureConverter(plain=frozenset({"paper.pdf"}))
    )

    document = notes.contents().documents[0]
    assert document.wrapper_dir is None
    assert document.md_path.name == "paper.md"


def test_each_document_of_a_batch_is_shaped_by_its_own_images(
    notes: Collection, tmp_path: Path
) -> None:
    figured = a_pdf(tmp_path / "figured.pdf", b"%PDF figured\n")
    plain = a_pdf(tmp_path / "plain.pdf", b"%PDF plain\n")

    add_notes(
        notes,
        [str(figured), str(plain)],
        converter=FigureConverter(plain=frozenset({"plain.pdf"})),
    )

    shapes = {
        document.frontmatter.title: document.wrapper_dir is not None
        for document in notes.contents().documents
    }
    assert shapes == {"figured": True, "plain": False}


def test_a_kept_original_sits_beside_the_images(
    notes: Collection, tmp_path: Path
) -> None:
    path = a_pdf(tmp_path / "paper.pdf")

    add_notes(
        notes,
        [str(path)],
        AddOptions(keep_original=True),
        converter=FigureConverter(),
    )

    document = notes.contents().documents[0]
    assert document.wrapper_dir is not None
    assert (document.wrapper_dir / FIGURE).read_bytes() == JPEG
    assert (document.wrapper_dir / "paper.pdf").read_bytes() == path.read_bytes()
    assert document.frontmatter.source.original == "paper.pdf"


# ---------------------------------------------------------------------------
# Duplicates
# ---------------------------------------------------------------------------


def test_adding_the_same_file_twice_produces_one_document(
    notes: Collection, tmp_path: Path
):
    path = a_note_file(tmp_path / "A note.md")

    add_notes(notes, [str(path)])
    second = add_notes(notes, [str(path)])

    assert len(notes.contents().documents) == 1
    assert second.outcomes[0].outcome is Outcome.UNCHANGED


def test_the_second_add_reports_a_duplicate_rather_than_failing(
    notes: Collection, tmp_path: Path
):
    """The corpus already holds the document and nothing was written, which is
    the absence of news rather than a failure."""
    path = a_note_file(tmp_path / "A note.md")
    add_notes(notes, [str(path)])

    report = add_notes(notes, [str(path)])

    outcome = report.outcomes[0]
    assert outcome.outcome is Outcome.UNCHANGED
    assert outcome.document_id == notes.contents().documents[0].id
    assert outcome.refusal == SameContent(document_id=outcome.document_id)


def test_a_duplicate_is_detected_before_any_conversion_runs(
    notes: Collection, tmp_path: Path
):
    """Re-adding a folder of fifty PDFs should cost fifty file reads, not
    fifty conversions whose results are then thrown away."""
    path = a_pdf(tmp_path / "paper.pdf")
    converter = CountingConverter()
    add_notes(notes, [str(path)], converter=converter)
    assert len(converter.converted_paths) == 1

    second = CountingConverter()
    report = add_notes(notes, [str(path)], converter=second)

    assert second.runs == []
    assert report.outcomes[0].outcome is Outcome.UNCHANGED


def test_the_same_file_named_twice_in_one_command_is_converted_once(
    notes: Collection, tmp_path: Path
):
    path = a_pdf(tmp_path / "paper.pdf")
    converter = CountingConverter()

    add_notes(notes, [str(path), str(path)], converter=converter)

    assert converter.converted_paths == [path]


def test_two_files_of_identical_content_in_one_batch_produce_one_document(
    notes: Collection, tmp_path: Path
):
    """The first write updates the uniqueness record, so the second sees it."""
    first = a_note_file(tmp_path / "a.md", "# Same content\n")
    second = a_note_file(tmp_path / "b.md", "# Same content\n")

    report = add_notes(notes, [str(first), str(second)])

    assert len(notes.contents().documents) == 1
    assert [outcome.outcome for outcome in report.outcomes] == [
        Outcome.ADDED,
        Outcome.UNCHANGED,
    ]


# ---------------------------------------------------------------------------
# Failures that do not stop the batch
# ---------------------------------------------------------------------------


def test_a_converter_failure_fails_only_its_own_document(
    notes: Collection, tmp_path: Path
):
    good = a_pdf(tmp_path / "good.pdf", b"%PDF good\n")
    bad = a_pdf(tmp_path / "doomed.pdf", b"%PDF bad\n")
    converter = CountingConverter(failing=frozenset({"doomed.pdf"}))

    report = add_notes(notes, [str(good), str(bad)], converter=converter)

    by_identifier = {outcome.identifier: outcome for outcome in report.outcomes}
    assert by_identifier[str(good)].outcome is Outcome.ADDED
    assert by_identifier[str(bad)].outcome is Outcome.FAILED
    assert by_identifier[str(bad)].refusal == NothingConverted(
        name="doomed.pdf",
        problem="one document was unreadable",
        path=str(bad),
        collection="notes",
    )
    assert len(notes.contents().documents) == 1


def test_an_unresolvable_identifier_fails_only_itself(
    notes: Collection, tmp_path: Path
):
    good = a_note_file(tmp_path / "A note.md")

    report = add_notes(notes, [str(good), "welman2024"])

    outcomes = {outcome.identifier: outcome.outcome for outcome in report.outcomes}
    assert outcomes[str(good)] is Outcome.ADDED
    assert outcomes["welman2024"] is Outcome.FAILED
    assert len(notes.contents().documents) == 1


def test_unresolvable_identifiers_share_one_reason_that_names_neither(
    notes: Collection,
):
    """Each outcome names its identifier already, and a reason that named
    it again made six missing files six reasons, which the window could
    not group (Brian, 2026-10-16)."""
    report = add_notes(notes, ["welman2024", "smith2023"])

    reasons = {
        outcome.refusal.text
        for outcome in report.outcomes
        if isinstance(outcome.refusal, Quoted)
    }
    assert len(reasons) == 1, reasons
    reason = reasons.pop()
    assert "welman2024" not in reason and "smith2023" not in reason


def test_an_argument_naming_nothing_stops_the_command_before_it_starts(
    notes: Collection, tmp_path: Path
):
    """Raised rather than collected: the command as typed cannot be carried
    out, and running the rest would leave the user to find the gap."""
    with pytest.raises(InputError):
        add_notes(notes, [f"{tmp_path}/*.md"])


# ---------------------------------------------------------------------------
# Walks
# ---------------------------------------------------------------------------


def test_a_walk_mirrors_its_subdirectories_onto_groups(
    notes: Collection, tmp_path: Path
):
    source = tmp_path / "code"
    a_note_file(source / "top.md", "# Top\n")
    a_note_file(source / "gains" / "x.md", "# X\n")

    add_notes(notes, [str(source)])

    written = {
        document.frontmatter.title: document.md_path.relative_to(notes.path).parent
        for document in notes.contents().documents
    }
    # Titled by filename rather than by heading: a note is something a
    # person wrote and named, and the name they typed is the one they will
    # look for. Concern #189.
    assert written == {"top": Path("."), "x": Path("gains")}


def test_a_group_is_a_prefix_over_a_walk_not_an_override(
    notes: Collection, tmp_path: Path
):
    """Collapsing every walked file into one flat group would undo the thing
    the mirrored structure is for: keeping a `README.md` per subdirectory
    apart."""
    source = tmp_path / "code"
    a_note_file(source / "gains" / "x.md", "# X\n")

    add_notes(notes, [str(source)], AddOptions(group="reading"))

    assert notes.contents().documents[0].md_path.relative_to(notes.path).parent == Path(
        "reading/gains"
    )


def test_a_group_places_a_named_file(notes: Collection, tmp_path: Path):
    add_notes(
        notes,
        [str(a_note_file(tmp_path / "A note.md"))],
        AddOptions(group="reading"),
    )

    assert notes.contents().documents[0].md_path.parent == notes.path / "reading"


def test_files_the_walk_declined_reach_the_report(notes: Collection, tmp_path: Path):
    """A walk that silently ignored half a directory would leave the user
    believing the corpus holds something it does not."""
    source = tmp_path / "code"
    a_note_file(source / "a.md", "# A\n")
    a_pdf(source / "binary.so", b"\x7fELF")

    report = add_notes(notes, [str(source)])

    skipped = [
        outcome for outcome in report.outcomes if outcome.outcome is Outcome.SKIPPED
    ]
    assert len(skipped) == 1
    assert "binary.so" in skipped[0].identifier


# ---------------------------------------------------------------------------
# Batching
# ---------------------------------------------------------------------------


def test_a_batch_is_converted_in_runs(notes: Collection, tmp_path: Path):
    """One run over a whole folder reports no progress and keeps nothing if
    it is interrupted, because the converter writes nothing until a run
    finishes."""
    paths = [
        a_pdf(tmp_path / f"p{index}.pdf", f"%PDF {index}\n".encode())
        for index in range(5)
    ]
    converter = CountingConverter()

    add_notes(
        notes,
        [str(path) for path in paths],
        AddOptions(batch_size=2),
        converter=converter,
    )

    assert [len(run) for run in converter.runs] == [2, 2, 1]


def test_a_batch_size_of_zero_is_one_run(notes: Collection, tmp_path: Path):
    paths = [
        a_pdf(tmp_path / f"p{index}.pdf", f"%PDF {index}\n".encode())
        for index in range(3)
    ]
    converter = CountingConverter()

    add_notes(
        notes,
        [str(path) for path in paths],
        AddOptions(batch_size=0),
        converter=converter,
    )

    assert len(converter.runs) == 1


def test_a_text_source_needs_no_converter_at_all(notes: Collection, tmp_path: Path):
    converter = CountingConverter()

    add_notes(notes, [str(a_note_file(tmp_path / "A note.md"))], converter=converter)

    assert converter.runs == []


# ---------------------------------------------------------------------------
# The event stream
# ---------------------------------------------------------------------------


def test_every_item_is_started_and_finished(notes: Collection, tmp_path: Path):
    first = a_note_file(tmp_path / "a.md", "# A\n")
    second = a_note_file(tmp_path / "b.md", "# B\n")
    recorder = Recorder()

    add_notes(notes, [str(first), str(second)], events=recorder)

    assert len(recorder.events_of_type(ItemStarted)) == 2
    assert len(recorder.events_of_type(ItemFinished)) == 2


def test_the_stream_says_what_became_of_each_item(notes: Collection, tmp_path: Path):
    path = a_note_file(tmp_path / "a.md", "# A\n")
    add_notes(notes, [str(path)])
    recorder = Recorder()

    add_notes(notes, [str(path)], events=recorder)

    assert recorder.outcomes() == {str(path): Outcome.UNCHANGED}


def test_a_note_from_a_file_keeps_the_filename_it_had(
    notes: Collection, tmp_path: Path
):
    """Brian added `kennis-readme.md` and got `notes/kennis.md`, because the
    file's first heading is `# kennis`. The name he typed is the name he
    recognises. Concern #189."""
    source = a_note_file(tmp_path / "kennis-readme.md", "# kennis\n\nProse.\n")

    add_notes(notes, [str(source)])

    stored = [path.name for path in notes.path.rglob("*.md")]
    assert stored == ["kennis-readme.md"]


def test_an_explicit_title_still_wins_over_the_filename(
    notes: Collection, tmp_path: Path
):
    """`--title` is an instruction, and the filename is only a default."""
    source = a_note_file(tmp_path / "kennis-readme.md", "# kennis\n\nProse.\n")

    add_notes(notes, [str(source)], AddOptions(title="Something else"))

    stored = [path.name for path in notes.path.rglob("*.md")]
    assert stored == ["Something else.md"]


def test_a_conversion_run_is_the_only_moment_there_is_to_report(
    notes: Collection, tmp_path: Path
):
    """`completed` counts runs that have **finished**.

    It used to be emitted at the top of the loop body, so a single PDF - one
    run - showed a full bar and then sat there for the twenty seconds mineru
    takes. A bar that reaches the end before the work starts is worse than
    no bar: it says the pause that follows is a hang. Concern #191.
    """
    paths = [
        a_pdf(tmp_path / f"p{index}.pdf", f"%PDF {index}\n".encode())
        for index in range(4)
    ]
    recorder = Recorder()

    add_notes(
        notes,
        [str(path) for path in paths],
        AddOptions(batch_size=2),
        converter=CountingConverter(),
        events=recorder,
    )

    # The conversion's runs, which come before the items' own count: that
    # begins with the (0, 4) said once every run has converted. Each run is
    # named by its first document as it starts (#761).
    items_counted = recorder.events.index(
        Progress(operation="add", completed=0, total=4)
    )
    converting = recorder.events[:items_counted]
    progress = [event for event in converting if isinstance(event, Progress)]
    assert [(event.completed, event.total) for event in progress] == [
        (0, 2),
        (1, 2),
        (2, 2),
    ]
    named = [event.item for event in converting if isinstance(event, ItemStarted)]
    assert named == [str(paths[0]), str(paths[2])]


def test_an_add_counts_its_items_as_each_one_finishes(
    notes: Collection, tmp_path: Path
):
    """Brian added a vault of 2594 notes and the window named one path after
    another with no count (#11): only a conversion said how far it was. Each
    count is said after its item finished and before the next one starts."""
    source = tmp_path / "vault"
    for index in range(3):
        a_note_file(source / f"n{index}.md", f"# Note {index}\n")
    recorder = Recorder()

    add_notes(notes, [str(source)], events=recorder)

    sequence = [
        ("progress", event.completed, event.total)
        if isinstance(event, Progress)
        else ("finished",)
        for event in recorder.events
        if isinstance(event, (Progress, ItemFinished))
    ]
    assert sequence == [
        ("progress", 0, 3),
        ("finished",),
        ("progress", 1, 3),
        ("finished",),
        ("progress", 2, 3),
        ("finished",),
        ("progress", 3, 3),
    ]


def test_no_conversion_is_reported_before_it_has_happened(
    notes: Collection, tmp_path: Path
):
    """The assertion that discriminates. Counting the events is not enough -
    an off-by-one emitting (1, 2) then (2, 2) has the right length and the
    right last value, and is the defect. What has to hold is the *ordering*:
    at the moment run `n` begins, `n - 1` runs have been reported done.
    """
    paths = [
        a_pdf(tmp_path / f"p{index}.pdf", f"%PDF {index}\n".encode())
        for index in range(4)
    ]
    recorder = Recorder()
    seen: list[tuple[int, int]] = []

    class _Witness(CountingConverter):
        def convert(self, paths: Sequence[Path]) -> ConversionBatch:
            reported = recorder.events_of_type(Progress)
            seen.append((len(self.runs), reported[-1].completed if reported else -1))
            return super().convert(paths)

    add_notes(
        notes,
        [str(path) for path in paths],
        AddOptions(batch_size=2),
        converter=_Witness(),
        events=recorder,
    )

    assert seen == [(0, 0), (1, 1)]


def test_the_operation_reports_its_counts_when_it_finishes(
    notes: Collection, tmp_path: Path
):
    path = a_note_file(tmp_path / "a.md", "# A\n")
    add_notes(notes, [str(path)])
    recorder = Recorder()

    add_notes(
        notes,
        [str(path), str(a_note_file(tmp_path / "b.md", "# B\n"))],
        events=recorder,
    )

    finished = recorder.events_of_type(OperationFinished)
    assert len(finished) == 1
    assert finished[0].counts == {Outcome.ADDED: 1, Outcome.UNCHANGED: 1}
    assert finished[0].elapsed_seconds >= 0


def test_a_dotfile_title_is_reported_as_a_diagnostic(notes: Collection, tmp_path: Path):
    """The dot is stripped so the filename stays visible to the walk, which
    means the file on disk is not named what the title says.

    Reached through `--title` here. It used to be reached through a `#
    .bashrc` heading, which since #189 is no longer what a note from a file
    is titled by - the case below covers the route that replaced it.
    """
    path = a_note_file(tmp_path / "bashrc.md", "# bashrc\n\nBody.\n")
    recorder = Recorder()

    add_notes(notes, [str(path)], AddOptions(title=".bashrc"), events=recorder)

    diagnostics = recorder.events_of_type(Diagnostic)
    assert len(diagnostics) == 1
    assert diagnostics[0].detail == TitleDotStripped(title=".bashrc")


def test_a_dotted_source_filename_is_reported_the_same_way(
    notes: Collection, tmp_path: Path
):
    """The route #189 created: the title now comes from the filename, so a
    source file that is itself a dotfile carries the dot into the title and
    has it stripped back out again."""
    path = a_note_file(tmp_path / ".bashrc.md", "# bashrc\n\nBody.\n")
    recorder = Recorder()

    add_notes(notes, [str(path)], events=recorder)

    diagnostics = recorder.events_of_type(Diagnostic)
    assert len(diagnostics) == 1
    assert diagnostics[0].detail == TitleDotStripped(title=".bashrc")


def test_an_add_that_went_smoothly_produces_no_diagnostics(
    notes: Collection, tmp_path: Path
):
    recorder = Recorder()

    add_notes(notes, [str(a_note_file(tmp_path / "a.md", "# A\n"))], events=recorder)

    assert recorder.events_of_type(Diagnostic) == []


def test_a_caller_wanting_only_the_report_need_not_supply_a_sink(
    notes: Collection, tmp_path: Path
):
    report = add_notes(notes, [str(a_note_file(tmp_path / "a.md", "# A\n"))])

    assert report.counts == {Outcome.ADDED: 1}


def test_adding_nothing_is_not_an_error(notes: Collection):
    report = add_notes(notes, [])

    assert report.outcomes == []
    assert report.counts == {}


# ---------------------------------------------------------------------------
# A collection holding a document kennis cannot read
# ---------------------------------------------------------------------------


def break_one_document(collection: Collection) -> Path:
    """Add a key that `extra="forbid"` refuses - which is what anybody editing
    YAML frontmatter by hand would try."""
    document = collection.contents().documents[0]
    text = document.md_path.read_text(encoding="utf-8")
    document.md_path.write_text(
        text.replace("title:", "tags: [physics]\ntitle:"), encoding="utf-8"
    )
    return document.md_path


def test_one_unreadable_document_does_not_stop_an_unrelated_add(
    notes: Collection, tmp_path: Path
):
    """The error used to name a document the user was not touching, and its
    own resolution named a command that would hit the same wall."""
    add_notes(notes, [str(a_note_file(tmp_path / "old.md", "# Old\n"))])
    break_one_document(notes)

    report = add_notes(notes, [str(a_note_file(tmp_path / "new.md", "# New\n"))])

    assert [outcome.outcome for outcome in report.outcomes] == [Outcome.ADDED]


def test_an_unreadable_document_is_reported_rather_than_passed_over(
    notes: Collection, tmp_path: Path
):
    """A corpus served nine tenths of in silence is worse than one that says
    what is wrong."""
    add_notes(notes, [str(a_note_file(tmp_path / "old.md", "# Old\n"))])
    broken = break_one_document(notes)
    recorder = Recorder()

    add_notes(
        notes, [str(a_note_file(tmp_path / "new.md", "# New\n"))], events=recorder
    )

    diagnostics = recorder.events_of_type(Diagnostic)
    assert len(diagnostics) == 1
    detail = diagnostics[0].detail
    assert isinstance(detail, DocumentSkipped)
    assert broken.name in detail.problem


def test_an_unreadable_document_still_reserves_its_identifier(
    notes: Collection, tmp_path: Path
):
    """Skipping it outright would let `mint_id` reissue its identifier, and
    two documents sharing one is a corruption worse than the first."""
    add_notes(notes, [str(a_note_file(tmp_path / "old.md", "# Old\n"))])
    broken = break_one_document(notes)
    taken = next(
        line.split(": ", 1)[1].strip()
        for line in broken.read_text(encoding="utf-8").splitlines()
        if line.startswith("id: ")
    )

    add_notes(notes, [str(a_note_file(tmp_path / "new.md", "# New\n"))])

    minted = [facts.identifier for facts in notes.survey()]
    assert minted.count(taken) == 1


def test_an_unreadable_document_still_answers_for_its_content(
    notes: Collection, tmp_path: Path
):
    """Its checksum is a plain YAML key, so re-adding its source is still
    recognised as a duplicate rather than writing a second copy."""
    source = a_note_file(tmp_path / "old.md", "# Old\n")
    add_notes(notes, [str(source)])
    break_one_document(notes)

    report = add_notes(notes, [str(source)])

    assert report.outcomes[0].outcome is Outcome.UNCHANGED
    assert len(notes.survey()) == 1


# ---------------------------------------------------------------------------
# What the conversion cost reaches the report
# ---------------------------------------------------------------------------
#
# The engine had the number and dropped it. Concern #146.


class PricedConverter(CountingConverter):
    """A converter that reports a cost, as the hosted one does."""

    def __init__(self, cents: float | None) -> None:
        super().__init__()
        self.cents = cents

    def convert(self, paths: Sequence[Path]) -> ConversionBatch:
        batch = super().convert(paths)
        return ConversionBatch(
            markdown=batch.markdown,
            front_page=batch.front_page,
            failure_reason=batch.failure_reason,
            cost_cents=self.cents,
        )


def test_the_conversion_cost_reaches_the_report(notes: Collection, tmp_path: Path):
    report = add_notes(
        notes,
        [str(a_pdf(tmp_path / "paper.pdf"))],
        converter=PricedConverter(7.6),
    )

    assert report.cost_cents == pytest.approx(7.6)


def test_the_cost_of_several_conversion_runs_is_summed(
    notes: Collection, tmp_path: Path
):
    """One run per batch, and `batch_size=1` forces two runs. The plan has to
    accumulate across them rather than keep the last."""
    paths = [
        str(a_pdf(tmp_path / "one.pdf", b"%PDF-1.7\nfirst\n")),
        str(a_pdf(tmp_path / "two.pdf", b"%PDF-1.7\nsecond\n")),
    ]

    report = add_notes(
        notes, paths, converter=PricedConverter(3.0), options=AddOptions(batch_size=1)
    )

    assert report.cost_cents == pytest.approx(6.0)


def test_a_converter_that_reports_no_cost_leaves_the_report_silent(
    notes: Collection, tmp_path: Path
):
    """Every local conversion. `None`, never `0.0`."""
    report = add_notes(
        notes,
        [str(a_pdf(tmp_path / "paper.pdf"))],
        converter=PricedConverter(None),
    )

    assert report.cost_cents is None


def test_the_repair_count_reaches_the_report(notes: Collection, tmp_path: Path):
    """Concern #146's shape, for the repair count."""

    class RepairingConverter(CountingConverter):
        def convert(self, paths: Sequence[Path]) -> ConversionBatch:
            batch = super().convert(paths)
            return ConversionBatch(
                markdown=batch.markdown,
                repairs={path: 7 for path in batch.markdown},
            )

    report = add_notes(
        notes, [str(a_pdf(tmp_path / "paper.pdf"))], converter=RepairingConverter()
    )

    assert report.repairs == 7


def test_a_duplicate_is_named_the_same_way_the_original_was(
    notes: Collection, tmp_path: Path
):
    """Brian, on first use: adding `kennis-readme.md` reported `+ kennis`,
    and adding it again reported `= kennis-readme.md`.

    Both are right and the pair is wrong. The title came from the file's own
    `# kennis` heading, which is what an added document is named by; an
    `UNCHANGED` outcome carried no title and fell through to the identifier.
    One report should not name documents two different ways.
    """
    path = a_note_file(tmp_path / "kennis-readme.md", "# kennis\n\nBody.\n")
    first = add_notes(notes, [str(path)])

    second = add_notes(notes, [str(path)])

    assert second.outcomes[0].outcome is Outcome.UNCHANGED
    # Both halves now say `kennis-readme`, which is also the name on disk:
    # #189 made the filename the title, and #181 made the two outcomes agree.
    assert second.outcomes[0].title == first.outcomes[0].title == "kennis-readme"


def test_a_duplicate_of_a_document_with_no_readable_title_still_reports(
    notes: Collection, tmp_path: Path
):
    """The survey is the lenient reader, so a document it cannot validate
    still reserves its identifier and its checksum. It may have no title to
    give, and the report falls back to the identifier as it always did."""
    path = a_note_file(tmp_path / "A note.md", "# A note\n\nBody.\n")
    add_notes(notes, [str(path)])
    stored = next(notes.path.rglob("*.md"))
    stored.write_text(
        stored.read_text(encoding="utf-8").replace("title: A note", "title:"),
        encoding="utf-8",
    )

    report = add_notes(notes, [str(path)])

    assert report.outcomes[0].outcome is Outcome.UNCHANGED
    assert report.outcomes[0].title in (None, "")


class CrashingRunConverter(CountingConverter):
    """A converter whose run holding `crashes` fails as a whole, as a
    timeout or a crash with no output does."""

    def __init__(self, crashes: str) -> None:
        super().__init__()
        self.crashes = crashes

    def convert(self, paths: Sequence[Path]) -> ConversionBatch:
        if any(path.name == self.crashes for path in paths):
            self.runs.append(tuple(paths))
            raise ConversionFailed("the converter stopped after 600 seconds")
        return super().convert(paths)


def test_a_run_that_fails_whole_fails_only_its_own_documents(
    notes: Collection, tmp_path: Path
):
    """A whole run raising took every run already converted with it: a
    50-PDF add with one bad file in its last run landed nothing."""
    pdfs = [
        a_pdf(tmp_path / f"{name}.pdf", f"%PDF-1.7\n{name}\n".encode())
        for name in ("one", "two", "three")
    ]

    report = add_notes(
        notes,
        [str(pdf) for pdf in pdfs],
        AddOptions(batch_size=2),
        converter=CrashingRunConverter("three.pdf"),
    )

    outcomes = {Path(outcome.identifier).name: outcome for outcome in report.outcomes}
    assert outcomes["one.pdf"].outcome is Outcome.ADDED
    assert outcomes["two.pdf"].outcome is Outcome.ADDED
    assert outcomes["three.pdf"].outcome is Outcome.FAILED
    assert isinstance(outcomes["three.pdf"].refusal, NothingConverted)
    assert "600 seconds" in (outcomes["three.pdf"].refusal.problem or "")


class RefusingConverter(CountingConverter):
    """A hosted converter whose key is rejected."""

    def convert(self, paths: Sequence[Path]) -> ConversionBatch:
        self.runs.append(tuple(paths))
        raise ConverterRefused("datalab did not accept the API key (401)")


def test_a_refused_converter_ends_the_add_with_its_remedy(
    notes: Collection, tmp_path: Path
):
    """Filed per run like a timeout, it became one "could not convert" per
    document, each without the command that mends the key."""
    pdfs = [
        a_pdf(tmp_path / f"{name}.pdf", f"%PDF-1.7\n{name}\n".encode())
        for name in ("one", "two", "three")
    ]
    converter = RefusingConverter()

    with pytest.raises(ConverterRefused) as raised:
        add_notes(
            notes,
            [str(pdf) for pdf in pdfs],
            AddOptions(batch_size=1),
            converter=converter,
        )

    assert raised.value.resolution == "kennis config init"
    assert len(converter.runs) == 1
