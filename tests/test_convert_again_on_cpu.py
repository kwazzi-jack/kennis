"""A conversion that failed on the graphics card offers to run again on
the CPU (#696, Brian's third round #745).

Not an automatic retry: the refusal says the run failed on the graphics
card, and each front end offers the task that fixes it - the command line
prints the command, the window draws a button that starts it. The setting
is left alone, because the failure depends on what else holds the card.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest
from click.testing import CliRunner
from starlette.datastructures import FormData

from kennis.engine.corpus import add as add_module
from kennis.engine.corpus import converters
from kennis.engine.corpus.add import AddOptions, add_notes
from kennis.engine.corpus.collection import Collection
from kennis.engine.corpus.converters import (
    ConversionBatch,
    MineruConverter,
    failed_on_graphics_card,
)
from kennis.engine.corpus.schema import SourceFormat
from kennis.engine.errors import ConversionFailed, GraphicsCardFailed
from kennis.engine.refusals import NothingConverted
from kennis.engine.shell import quoted_for_this_shell
from kennis.gui.repairs import CONVERT_ON_CPU, repairs_for
from kennis.render.refusals import remedies_for_refusal

CARD_ERROR = (
    "[ONNXRuntimeError] : 1 : FAIL : WebGPU error scope failed. type=2. "
    "[Invalid Buffer (unlabeled)] is invalid due to a previous error."
)


class FailingConverter:
    """Fails every document, as a whole run or one at a time."""

    name = "failing"
    variant = ""
    formats: frozenset[SourceFormat] = frozenset({"pdf"})

    def __init__(self, *, whole_run: bool, on_card: bool) -> None:
        self.whole_run = whole_run
        self.on_card = on_card

    def is_available(self) -> bool:
        return True

    def install_hint(self) -> str:
        return "nothing to install"

    def convert(self, paths: Sequence[Path]) -> ConversionBatch:
        if self.whole_run:
            raise (GraphicsCardFailed if self.on_card else ConversionFailed)(
                "mineru failed"
            )
        return ConversionBatch(
            markdown={},
            failure_reason="mineru failed",
            graphics_fault=self.on_card,
        )


def a_pdf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.7\nfake\n")
    return path


@pytest.fixture
def notes(tmp_path: Path) -> Collection:
    return Collection(root=tmp_path / "corpus", name="notes")


# ---------------------------------------------------------------------------
# The engine records the fact


def test_a_card_error_is_recognised_unless_the_run_was_on_the_cpu() -> None:
    assert failed_on_graphics_card(CARD_ERROR, "auto")
    assert failed_on_graphics_card("CUDA out of memory", "gpu")
    assert not failed_on_graphics_card(CARD_ERROR, "cpu")
    assert not failed_on_graphics_card("the PDF is encrypted", "auto")


@pytest.mark.parametrize("whole_run", [True, False])
def test_a_document_that_failed_on_the_card_says_so(
    notes: Collection, tmp_path: Path, whole_run: bool
) -> None:
    pdf = a_pdf(tmp_path / "in" / "Thompson.pdf")

    report = add_notes(
        notes,
        [str(pdf)],
        AddOptions(group="textbooks"),
        converter=FailingConverter(whole_run=whole_run, on_card=True),
    )

    (outcome,) = report.outcomes
    refusal = outcome.refusal
    assert isinstance(refusal, NothingConverted)
    assert refusal.on_graphics_card
    assert refusal.path == str(pdf)
    assert refusal.collection == "notes"
    assert refusal.group == "textbooks"


@pytest.mark.parametrize("whole_run", [True, False])
def test_any_other_failure_does_not(
    notes: Collection, tmp_path: Path, whole_run: bool
) -> None:
    pdf = a_pdf(tmp_path / "in" / "Thompson.pdf")

    report = add_notes(
        notes,
        [str(pdf)],
        converter=FailingConverter(whole_run=whole_run, on_card=False),
    )

    refusal = report.outcomes[0].refusal
    assert isinstance(refusal, NothingConverted)
    assert not refusal.on_graphics_card


def test_the_cpu_asked_for_one_add_overrides_the_setting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))

    converter = converters.default_converter("cpu")

    assert isinstance(converter, MineruConverter)
    assert converter.options.device == "cpu"
    configured = converters.default_converter()
    assert isinstance(configured, MineruConverter)
    assert configured.options.device == "auto"


def test_an_add_asking_for_the_cpu_converts_on_it(
    monkeypatch: pytest.MonkeyPatch, notes: Collection, tmp_path: Path
) -> None:
    asked: list[str | None] = []

    def chosen(device: str | None = None) -> FailingConverter:
        asked.append(device)
        return FailingConverter(whole_run=True, on_card=False)

    monkeypatch.setattr(add_module, "default_converter", chosen)

    add_notes(notes, [str(a_pdf(tmp_path / "in" / "a.pdf"))], AddOptions(device="cpu"))

    assert asked == ["cpu"]


# ---------------------------------------------------------------------------
# The command line prints the command


def on_card(path: str = "/papers/Thompson et al.pdf") -> NothingConverted:
    return NothingConverted(
        name=Path(path).name,
        problem="mineru failed",
        path=path,
        collection="literature",
        group="textbooks",
        on_graphics_card=True,
    )


def test_the_command_line_prints_the_add_on_the_cpu() -> None:
    (command,) = remedies_for_refusal(on_card())

    # Quoted for the shell it is printed in: single quotes on POSIX,
    # double on Windows.
    assert command == (
        "kennis corpus add --collection literature --group textbooks "
        f"--device cpu {quoted_for_this_shell('/papers/Thompson et al.pdf')}"
    )


def test_no_command_for_a_failure_off_the_card() -> None:
    refusal = NothingConverted(
        name="a.pdf", problem="encrypted", path="/a.pdf", collection="notes"
    )

    assert remedies_for_refusal(refusal) == ()


def test_corpus_add_takes_a_device(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from kennis.cli.__main__ import main
    from kennis.client import api

    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    run = CliRunner()
    assert run.invoke(main, ["corpus", "init"]).exit_code == 0
    seen: list[AddOptions] = []

    def recorded(*args: object, **kwargs: object) -> object:
        seen.extend(arg for arg in args if isinstance(arg, AddOptions))
        raise SystemExit(0)

    monkeypatch.setattr(api, "add", recorded)
    pdf = str(a_pdf(tmp_path / "a.pdf"))

    run.invoke(main, ["corpus", "add", "-n", "--device", "cpu", pdf])
    run.invoke(main, ["corpus", "add", "-n", pdf])

    assert [options.device for options in seen] == ["cpu", None]


def test_the_device_and_the_retry_cross_to_the_service() -> None:
    from kennis.protocol.wire import dump, load_as

    options = load_as(dump(AddOptions(device="cpu")), AddOptions)
    refusal = on_card()

    assert options.device == "cpu"
    assert load_as(dump(refusal), NothingConverted) == refusal


# ---------------------------------------------------------------------------
# The window draws a button that starts it


def test_the_window_offers_the_add_on_the_cpu() -> None:
    (repair,) = repairs_for(on_card())

    assert repair.label == CONVERT_ON_CPU
    assert repair.collection == "literature"
    assert repair.identifiers == "/papers/Thompson et al.pdf"
    assert dict(repair.fields) == {"device": "cpu", "group": "textbooks"}
    assert repair.icon == "refresh-cw"


def test_no_button_for_a_failure_off_the_card() -> None:
    refusal = NothingConverted(
        name="a.pdf", problem="encrypted", path="/a.pdf", collection="notes"
    )

    assert repairs_for(refusal) == ()


def test_the_window_s_add_reads_the_device(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from kennis.cli.__main__ import main
    from kennis.context import existing_corpus
    from kennis.gui.routes import add as add_route

    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    assert CliRunner().invoke(main, ["corpus", "init"]).exit_code == 0
    context = existing_corpus()

    asked = add_route._add_options(context, FormData({"device": "cpu"}))
    unknown = add_route._add_options(context, FormData({"device": "abacus"}))
    absent = add_route._add_options(context, FormData({}))

    assert isinstance(asked, AddOptions) and asked.device == "cpu"
    assert isinstance(unknown, AddOptions) and unknown.device is None
    assert isinstance(absent, AddOptions) and absent.device is None
