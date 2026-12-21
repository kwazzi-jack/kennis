"""The converter interface, and MinerU behind it.

Almost no test runs the real MinerU. A fake `mineru` on `PATH` pins the
contract that matters: one process per batch, per-document reporting, a
timeout, and an install hint when the tool is absent.

**One test does run it**, marked `slow` and skipped when the binary is
absent. For five milestones there was none, so the flags were tested and the
conversion was not, on the heaviest dependency kennis has (concern #109).
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from kennis.engine.corpus import converters
from kennis.engine.corpus.converters import (
    ConversionBatch,
    Device,
    MineruConverter,
    MineruOptions,
    Quality,
    _stage,
    default_converter,
)
from kennis.engine.errors import (
    ConversionFailed,
    ConverterUnavailable,
    GraphicsCardFailed,
)
from platforms import needs_a_posix_shell


def a_pdf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.7\nnot really a pdf\n")
    return path


# ---------------------------------------------------------------------------
# Availability
# ---------------------------------------------------------------------------


def test_the_converter_knows_whether_it_can_run(fake_mineru: Path):
    assert MineruConverter().is_available() is True


def test_an_absent_converter_says_so(no_mineru: None):
    assert MineruConverter().is_available() is False


def test_a_missing_converter_reports_how_to_install_it(no_mineru: None, tmp_path: Path):
    """Never an `ImportError`: the tool is driven as a subprocess precisely so
    that its absence is a fact to report rather than an import that explodes."""
    with pytest.raises(ConverterUnavailable) as raised:
        MineruConverter().convert([a_pdf(tmp_path / "paper.pdf")])

    message = f"{raised.value} {raised.value.resolution}"
    assert "mineru" in message
    assert "uv sync" in message


def test_the_install_hint_is_reported_once_for_a_whole_batch(
    no_mineru: None, tmp_path: Path
):
    """A folder of fifty PDFs would otherwise produce fifty copies of the same
    instructions, one at a time, over a run that cannot succeed."""
    paths = [a_pdf(tmp_path / f"paper-{index}.pdf") for index in range(50)]

    with pytest.raises(ConverterUnavailable) as raised:
        MineruConverter().convert(paths)

    assert str(raised.value).count("--extra") <= 1


def test_the_hint_names_the_formats_that_needed_the_converter(
    no_mineru: None, tmp_path: Path
):
    with pytest.raises(ConverterUnavailable) as raised:
        MineruConverter().convert(
            [a_pdf(tmp_path / "a.pdf"), a_pdf(tmp_path / "b.docx")]
        )

    assert "DOCX" in str(raised.value)
    assert "PDF" in str(raised.value)


def test_converting_nothing_needs_no_converter(no_mineru: None):
    """An empty batch must not fail on a tool it was never going to run."""
    assert MineruConverter().convert([]) == ConversionBatch(markdown={})


def test_the_converter_declares_which_formats_it_handles():
    assert MineruConverter().formats == frozenset({"pdf", "docx", "pptx", "xlsx"})


def test_the_default_converter_is_the_only_one_v0_1_has():
    assert isinstance(default_converter(), MineruConverter)


def test_the_settings_choose_the_tier_device_and_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KENNIS_CONVERSION_QUALITY", "fast")
    monkeypatch.setenv("KENNIS_CONVERSION_DEVICE", "cpu")
    monkeypatch.setenv("KENNIS_CONVERSION_THREADS", "3")
    monkeypatch.setenv("KENNIS_CONVERSION_TIMEOUT_MINUTES", "5")

    converter = default_converter()

    assert isinstance(converter, MineruConverter)
    assert converter.options == MineruOptions(
        quality="fast", device="cpu", threads=3, seconds_per_document=300
    )
    assert converter.variant == "basic"


def test_every_quality_a_person_can_choose_has_a_tier() -> None:
    """The setting's values are written in two places, the settings model
    and the converter's table; a value only one of them knows would be
    accepted by `config set` and then fail at the first conversion."""
    from typing import get_args

    from kennis.engine.settings import ConversionSettings

    offered = get_args(ConversionSettings.model_fields["quality"].annotation)

    assert set(offered) == set(converters.TIERS)
    assert set(offered) == set(get_args(Quality.__value__))


# ---------------------------------------------------------------------------
# Conversion
# ---------------------------------------------------------------------------


def test_a_batch_comes_back_keyed_by_the_original_path(
    fake_mineru: Path, tmp_path: Path
):
    first = a_pdf(tmp_path / "first.pdf")
    second = a_pdf(tmp_path / "second.pdf")

    batch = MineruConverter().convert([first, second])

    assert set(batch.markdown) == {first, second}
    assert "Converted body." in batch.markdown[first]


def test_two_documents_of_the_same_name_do_not_collide(
    fake_mineru: Path, tmp_path: Path
):
    """MinerU names its output directory after the input's stem, so two
    `README.pdf` from different folders would write to the same place and one
    would silently win."""
    first = a_pdf(tmp_path / "one" / "README.pdf")
    second = a_pdf(tmp_path / "two" / "README.pdf")

    batch = MineruConverter().convert([first, second])

    assert set(batch.markdown) == {first, second}


def test_the_whole_batch_is_one_process(fake_mineru: Path, tmp_path: Path):
    """MinerU spends around twenty seconds loading its model stack before it
    converts anything, so a process per document pays that toll every time."""
    paths = [a_pdf(tmp_path / f"p{index}.pdf") for index in range(4)]

    MineruConverter().convert(paths)

    runs = [
        line
        for line in fake_mineru.read_text(encoding="utf-8").splitlines()
        if line.startswith("run ")
    ]
    assert runs == ["run inputs=4"]


def test_page_one_text_is_carried_out_of_the_temporary_directory(
    fake_mineru: Path, tmp_path: Path
):
    """A paper's own identifier is systematically absent from the converted
    markdown - MinerU classifies the `arXiv:` stamp as page furniture - and it
    survives only in `structured_content.json`, which is discarded with
    the run."""
    path = a_pdf(tmp_path / "paper.pdf")

    batch = MineruConverter().convert([path])

    # Margin text first, although the title comes first on the page: a
    # paper's own stamp is furniture, and what it cites is not.
    assert batch.front_page[path].startswith("arXiv:1101.1764v2")


def test_a_footnote_is_page_text_but_not_a_stamp(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A footnote is where a paper cites another (#689): its identifier is
    page text to search when the stamps hold none, never a stamp."""
    monkeypatch.setenv("MINERU_FAKE_FOOTNOTE", "https://arxiv.org/abs/2501.09488")
    path = a_pdf(tmp_path / "paper.pdf")

    batch = MineruConverter().convert([path])

    assert "2501.09488" in batch.front_page[path]
    assert "2501.09488" not in batch.stamps[path]
    assert batch.stamps[path].startswith("arXiv:1101.1764v2")


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------


def figure_of(staged_stem: str) -> bytes:
    """What the fake MinerU writes as the one figure of the document it
    staged under `staged_stem`: a JPEG's first bytes, then words."""
    return b"\xff\xd8\xff\xe0 figure of " + staged_stem.encode()


def kept_name(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()[:16] + ".jpg"


def test_the_image_a_document_links_is_carried_out_with_it(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The images are in the run's temporary directory and nowhere else:
    what is not carried out of it is gone when `convert` returns (#134)."""
    monkeypatch.setenv("MINERU_FAKE_IMAGES", "1")
    path = a_pdf(tmp_path / "paper.pdf")

    batch = MineruConverter().convert([path])

    figure = figure_of("0000-paper")
    assert batch.images[path] == {kept_name(figure): figure}


def test_the_markdown_links_the_image_by_the_name_it_is_kept_under(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After everything `convert` does to the markdown - the link has to
    survive normalisation and the ligature repair as it was rewritten."""
    monkeypatch.setenv("MINERU_FAKE_IMAGES", "1")
    path = a_pdf(tmp_path / "paper.pdf")

    batch = MineruConverter().convert([path])

    (name,) = batch.images[path]
    assert f"![]({name})  \nFigure 1. A caption." in batch.markdown[path]
    assert "images/" not in batch.markdown[path]


def test_an_image_the_markdown_does_not_link_is_left_behind(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINERU_FAKE_IMAGES", "1")
    path = a_pdf(tmp_path / "paper.pdf")

    batch = MineruConverter().convert([path])

    assert all(b"a crop" not in content for content in batch.images[path].values())
    assert len(batch.images[path]) == 1


def test_each_document_of_a_batch_gets_its_own_images(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MinerU gives the figure the same file name in both documents'
    directories here, so an image looked up by name alone would hand one
    document the other's."""
    monkeypatch.setenv("MINERU_FAKE_IMAGES", "1")
    first = a_pdf(tmp_path / "first.pdf")
    second = a_pdf(tmp_path / "second.pdf")

    batch = MineruConverter().convert([first, second])

    assert list(batch.images[first].values()) == [figure_of("0000-first")]
    assert list(batch.images[second].values()) == [figure_of("0001-second")]


def test_a_document_that_links_no_image_has_none(
    fake_mineru: Path, tmp_path: Path
) -> None:
    path = a_pdf(tmp_path / "paper.pdf")

    batch = MineruConverter().convert([path])

    assert not batch.images.get(path)


def test_a_converter_failure_fails_only_its_own_document(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A path missing from `markdown` is that document's failure alone. The
    tool converts what it can and records the rest in its own log, so one bad
    file must not cost the others."""
    good = a_pdf(tmp_path / "good.pdf")
    bad = a_pdf(tmp_path / "doomed.pdf")
    monkeypatch.setenv("MINERU_FAKE_SKIP", "doomed")

    batch = MineruConverter().convert([good, bad])

    assert good in batch.markdown
    assert bad not in batch.markdown


def test_a_nonzero_exit_with_some_output_is_a_reason_not_a_failure(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    good = a_pdf(tmp_path / "good.pdf")
    monkeypatch.setenv("MINERU_FAKE_EXIT", "1")

    batch = MineruConverter().convert([good])

    assert good in batch.markdown
    assert batch.failure_reason is not None


def test_a_run_that_produced_nothing_at_all_is_a_failure(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("MINERU_FAKE_SKIP", "doomed")
    monkeypatch.setenv("MINERU_FAKE_EXIT", "1")

    with pytest.raises(ConversionFailed):
        MineruConverter().convert([a_pdf(tmp_path / "doomed.pdf")])


def test_a_converter_that_cannot_be_started_is_reported_not_raised_raw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """An unexecutable file on PATH is found by `which` and then fails to run;
    the caller must see a domain exception rather than an `OSError`."""
    binary_dir = tmp_path / "bin"
    binary_dir.mkdir()
    (binary_dir / "mineru-kit").write_text("not executable", encoding="utf-8")
    monkeypatch.setenv("PATH", f"{binary_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(
        "kennis.engine.corpus.converters.shutil.which",
        lambda name: str(binary_dir / "mineru-kit"),
    )

    with pytest.raises(ConversionFailed):
        MineruConverter().convert([a_pdf(tmp_path / "paper.pdf")])


# ---------------------------------------------------------------------------
# Options
# ---------------------------------------------------------------------------


def logged(log: Path) -> dict[str, str]:
    """The fake's log as `name=value` pairs, the last run's values."""
    pairs: dict[str, str] = {}
    for line in log.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.partition("=")
        if separator and " " not in name:
            pairs[name] = value
    return pairs


@pytest.mark.parametrize(
    ("quality", "tier"),
    [("text-only", "flash"), ("fast", "basic"), ("best", "standard")],
)
def test_each_quality_runs_its_tier_and_asks_for_files(
    fake_mineru: Path, tmp_path: Path, quality: Quality, tier: str
) -> None:
    """`--format zip`, because plain markdown embeds every image as base64
    inside the text kennis would index."""
    MineruConverter(MineruOptions(quality=quality)).convert(
        [a_pdf(tmp_path / "paper.pdf")]
    )

    run = logged(fake_mineru)
    assert run["tier"] == tier
    assert run["format"] == "zip"


def test_the_default_quality_is_the_best(fake_mineru: Path, tmp_path: Path) -> None:
    MineruConverter().convert([a_pdf(tmp_path / "paper.pdf")])

    assert logged(fake_mineru)["tier"] == "standard"


@pytest.mark.parametrize(
    ("device", "small_models", "reading_model"),
    [("cpu", "cpu", "cpu"), ("gpu", "gpu", "vulkan")],
)
def test_a_chosen_device_reaches_both_kinds_of_model(
    fake_mineru: Path,
    tmp_path: Path,
    device: Device,
    small_models: str,
    reading_model: str,
) -> None:
    MineruConverter(MineruOptions(device=device)).convert(
        [a_pdf(tmp_path / "paper.pdf")]
    )

    run = logged(fake_mineru)
    assert run["MINERU_MODEL_ONNX_DEVICE"] == small_models
    assert run["MINERU_LLAMA_CPP_BACKEND"] == reading_model


def test_auto_and_no_thread_count_leave_mineru_to_choose(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Removed, not merely left unset, so a value exported in the person's
    shell cannot decide for them either."""
    for name in (
        "MINERU_MODEL_ONNX_DEVICE",
        "MINERU_LLAMA_CPP_BACKEND",
        "MINERU_INTRA_OP_NUM_THREADS",
        "MINERU_CPU_NUM_THREADS",
    ):
        monkeypatch.setenv(name, "2")

    MineruConverter(MineruOptions(device="auto", threads=0)).convert(
        [a_pdf(tmp_path / "paper.pdf")]
    )

    run = logged(fake_mineru)
    assert run["MINERU_MODEL_ONNX_DEVICE"] == "unset"
    assert run["MINERU_LLAMA_CPP_BACKEND"] == "unset"
    assert run["MINERU_INTRA_OP_NUM_THREADS"] == "unset"
    assert run["MINERU_CPU_NUM_THREADS"] == "unset"


def test_a_thread_count_reaches_the_models(fake_mineru: Path, tmp_path: Path) -> None:
    MineruConverter(MineruOptions(threads=6)).convert([a_pdf(tmp_path / "paper.pdf")])

    run = logged(fake_mineru)
    assert run["MINERU_INTRA_OP_NUM_THREADS"] == "6"
    assert run["MINERU_CPU_NUM_THREADS"] == "6"


def test_a_setting_of_auto_is_expressed_by_the_variable_being_absent(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """MinerU rejects the literal string for its model source. The variable
    is actively removed, so an `auto` already exported in the user's shell
    cannot reach it either."""
    monkeypatch.setenv("MINERU_MODEL_SOURCE", "auto")

    MineruConverter(MineruOptions(model_source="auto")).convert(
        [a_pdf(tmp_path / "paper.pdf")]
    )

    assert logged(fake_mineru)["MINERU_MODEL_SOURCE"] == "unset"


def test_an_explicit_setting_reaches_the_process(fake_mineru: Path, tmp_path: Path):
    MineruConverter(MineruOptions(model_source="huggingface")).convert(
        [a_pdf(tmp_path / "paper.pdf")]
    )

    assert logged(fake_mineru)["MINERU_MODEL_SOURCE"] == "huggingface"


def test_the_conversion_never_asks_for_the_hosted_service(
    fake_mineru: Path, tmp_path: Path
) -> None:
    """`--remote` uploads the document to mineru.net."""
    MineruConverter().convert([a_pdf(tmp_path / "paper.pdf")])

    assert "--remote" not in logged(fake_mineru)["flags"]


def test_mineru_4_markup_is_reduced_to_the_text_it_wraps(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A footnote arrives wrapped in a styled span, and the fastest tier
    writes a placeholder after every figure whose only sentence is a stock
    one: the footnote's words are kept, the wrapper and the placeholder are
    not."""
    monkeypatch.setenv("MINERU_FAKE_MARKUP", "1")
    path = a_pdf(tmp_path / "paper.pdf")

    markdown = MineruConverter().convert([path]).markdown[path]

    assert "E-mail: someone@example.org" in markdown
    assert "docvortex" not in markdown
    assert "<span" not in markdown
    assert "<small>" not in markdown
    assert "please refer to the figure legend" not in markdown
    assert "<details>" not in markdown


def test_a_failed_document_is_named_in_the_reason(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MinerU 4 says which file failed on an `Error:` line, and ends its
    output with a summary that says only how many; the reason is the first."""
    good = a_pdf(tmp_path / "good.pdf")
    bad = a_pdf(tmp_path / "doomed.pdf")
    monkeypatch.setenv("MINERU_FAKE_SKIP", "doomed")

    batch = MineruConverter().convert([good, bad])

    assert batch.failure_reason is not None
    assert "doomed" in batch.failure_reason
    assert "file_corrupted" in batch.failure_reason


@needs_a_posix_shell
def test_a_run_that_overruns_its_timeout_is_cancelled_and_says_nothing_was_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """There was no timeout at all in the original, which meant one wedged
    conversion hung the whole command with nothing to interrupt but Ctrl-C."""
    binary_dir = tmp_path / "bin"
    binary_dir.mkdir()
    script = binary_dir / "mineru-kit"
    script.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{binary_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr("kennis.engine.corpus.converters._STARTUP_GRACE_SECONDS", 0)

    with pytest.raises(ConversionFailed) as raised:
        MineruConverter(MineruOptions(seconds_per_document=1)).convert(
            [a_pdf(tmp_path / "paper.pdf")]
        )

    assert "Nothing was written" in str(raised.value)


@needs_a_posix_shell
def test_a_cancelled_run_ends_what_it_started_as_well(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Only the process kennis started was killed, so MinerU's own helpers -
    a model server holding the GPU - went on running after the run was
    said to be cancelled."""
    marker = tmp_path / "still-running"
    binary_dir = tmp_path / "bin"
    binary_dir.mkdir()
    script = binary_dir / "mineru-kit"
    script.write_text(
        f"#!/bin/sh\n(sleep 2; touch '{marker}') &\nsleep 30\n", encoding="utf-8"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{binary_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr("kennis.engine.corpus.converters._STARTUP_GRACE_SECONDS", 0)

    with pytest.raises(ConversionFailed):
        MineruConverter(MineruOptions(seconds_per_document=1)).convert(
            [a_pdf(tmp_path / "paper.pdf")]
        )
    time.sleep(2.5)

    assert not marker.exists()


@pytest.mark.parametrize("count", [1, 4])
def test_a_run_that_times_out_names_the_setting_that_lengthens_it(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int
):
    """The limit is per document, so half a batch gets half the time and a
    smaller batch is no remedy (#695): the remedy is a longer limit, for one
    document as for several."""

    def expire(*args: object, **kwargs: object) -> object:
        raise subprocess.TimeoutExpired(cmd="mineru", timeout=1)

    monkeypatch.setattr("kennis.engine.corpus.converters._run_as_group", expire)
    pdfs = [a_pdf(tmp_path / f"paper-{index}.pdf") for index in range(count)]

    with pytest.raises(ConversionFailed) as raised:
        MineruConverter(MineruOptions(seconds_per_document=90 * 60)).convert(pdfs)

    assert raised.value.resolution == "kennis config set conversion.timeout_minutes 180"
    assert "90 minutes a document" in str(raised.value)


def test_the_longer_limit_it_suggests_is_one_the_setting_accepts(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Twice a week is a value `config set` refuses."""

    def expire(*args: object, **kwargs: object) -> object:
        raise subprocess.TimeoutExpired(cmd="mineru", timeout=1)

    monkeypatch.setattr("kennis.engine.corpus.converters._run_as_group", expire)
    a_week = 7 * 24 * 60

    with pytest.raises(ConversionFailed) as raised:
        MineruConverter(MineruOptions(seconds_per_document=a_week * 60)).convert(
            [a_pdf(tmp_path / "paper.pdf")]
        )

    assert raised.value.resolution == (
        f"kennis config set conversion.timeout_minutes {a_week}"
    )


def test_a_document_gets_four_hours_by_default(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Measured 2026-11-22: a 910-page textbook was cancelled at 1200 s on a
    laptop GPU, and a CPU reads about 16 s a page (#139), so four hours for
    the book there. The limit catches a conversion that will never finish,
    not a slow one (Brian, 2026-11-22, #695)."""
    given: list[float] = []
    real_run = converters._run_as_group

    def run(command: list[str], *, env: dict[str, str], timeout: float) -> object:
        given.append(timeout)
        return real_run(command, env=env, timeout=timeout)

    monkeypatch.setattr("kennis.engine.corpus.converters._run_as_group", run)

    default_converter().convert(
        [a_pdf(tmp_path / "one.pdf"), a_pdf(tmp_path / "two.pdf")]
    )

    assert given == [900 + 2 * 4 * 60 * 60]


# ---------------------------------------------------------------------------
# Against the real MinerU
# ---------------------------------------------------------------------------


def a_real_pdf(path: Path) -> Path:
    """A two-page paper, built rather than committed.

    Built so the expected text is visible in the test that asserts it, and
    so no binary fixture has to be carried in the repository.
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    pdf = canvas.Canvas(str(path), pagesize=A4)
    _, height = A4
    pdf.setFont("Helvetica-Bold", 16)
    pdf.drawString(72, height - 90, "Wideband Calibration of Aperture Arrays")
    pdf.setFont("Helvetica", 8)
    # Where a preprint stamps its identity: the furniture MinerU classifies
    # and the markdown throws away, which is the whole reason `front_page`
    # exists beside it.
    pdf.drawString(72, 60, "arXiv:2501.01234v1 [astro-ph.IM]")
    pdf.setFont("Helvetica", 11)
    body = pdf.beginText(72, height - 140)
    for line in [
        "Abstract",
        "",
        "We present a method for wideband gain calibration of aperture array",
        "interferometers, solving for a per-antenna residual jointly with a",
        "smooth spectral component.",
    ]:
        body.textLine(line)
    pdf.drawText(body)
    pdf.showPage()
    pdf.setFont("Helvetica", 11)
    second = pdf.beginText(72, height - 90)
    second.textLine("2. The measurement equation")
    pdf.drawText(second)
    pdf.showPage()
    pdf.save()
    return path


@pytest.mark.slow
def test_mineru_converts_a_real_pdf(tmp_path: Path):
    """The one test that proves the conversion rather than the command line.

    `slow` rather than `network`: the models are cached after the first run,
    and what this costs afterwards is patience rather than a host being up.
    """
    if shutil.which("mineru-kit") is None:
        pytest.skip("mineru is not installed; uv sync")

    path = a_real_pdf(tmp_path / "paper.pdf")

    batch = MineruConverter().convert([path])

    markdown = batch.markdown[path]
    assert "Wideband Calibration of Aperture Arrays" in markdown
    assert "per-antenna residual" in markdown
    assert "measurement equation" in markdown
    # The arXiv stamp is page furniture, so it belongs in the front page and
    # not in the body. Both halves matter: an identity read out of the body
    # would be one the chunker also indexes as prose.
    assert "arXiv:2501.01234" in batch.front_page[path]
    assert "arXiv:2501.01234" not in markdown


def test_a_local_conversion_claims_no_cost():
    """MinerU is told nothing about money and must say nothing about it.
    `None` rather than `0.0`, which would be a claim. Concern #146."""
    from kennis.engine.corpus.converters import ConversionBatch

    assert ConversionBatch(markdown={}).cost_cents is None


# ---------------------------------------------------------------------------
# Normalisation and ligature repair in the conversion path
# ---------------------------------------------------------------------------
#
# Concerns #151-#154. What a converter hands back is stored, indexed and
# chunked as-is, so HTML left in it is a retrieval defect and so is a word
# with a letter missing.


def a_hyphenated_pdf(path: Path) -> Path:
    """A PDF whose text layer breaks a word across two drawn runs.

    pypdfium2 marks the boundary between text runs with U+FFFE, which is
    also where a hyphenation across a line lands. Without joining across it,
    `numerical` enters the vocabulary as `numer` and `ical`, and every
    correctly converted word whose only appearance is broken looks absent.
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    path.parent.mkdir(parents=True, exist_ok=True)
    pdf = canvas.Canvas(str(path), pagesize=A4)
    pdf.drawString(72, 700, "The calculation is numer-")
    pdf.drawString(72, 680, "ical and the effects differ.")
    pdf.save()
    return path


def test_the_vocabulary_joins_words_broken_across_a_line(tmp_path: Path):
    from kennis.engine.corpus.textlayer import read_text_layer

    vocabulary = read_text_layer(a_hyphenated_pdf(tmp_path / "broken.pdf")).vocabulary

    assert "numerical" in vocabulary
    # The halves are kept too: a half is often a real word elsewhere.
    assert "numer" in vocabulary


def test_the_vocabulary_closes_the_pdf_it_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A long-lived process - the window - converts many PDFs, and each one
    left open is a file handle held until exit, and on Windows a source
    that cannot be moved or deleted. `close()` sets `raw` to None, and
    closing the document closes its pages and text pages with it."""
    import pypdfium2

    from kennis.engine.corpus.textlayer import read_text_layer

    opened: list[pypdfium2.PdfDocument] = []
    original = pypdfium2.PdfDocument

    def recording(*arguments: object, **options: object) -> pypdfium2.PdfDocument:
        document = original(*arguments, **options)
        opened.append(document)
        return document

    monkeypatch.setattr(pypdfium2, "PdfDocument", recording)
    read_text_layer(a_hyphenated_pdf(tmp_path / "broken.pdf"))

    [document] = opened
    assert document.raw is None


def test_reading_the_vocabulary_leaves_nothing_for_exit_to_close(tmp_path: Path):
    """The symptom Brian saw after a successful `corpus add`: pypdfium2
    closes what is still open at interpreter exit and lists it on stderr.
    Only a real process reaches exit.

    **Two conditions, and the test passed against the defect until both
    were reproduced.** An unclosed `PdfDocument` sits in a reference cycle,
    so it reaches exit only if no collection runs first - hence
    `gc.disable()`. And at exit, two handlers race in last-registered-first
    order: pypdfium2's `destroy_lib`, registered on import, which closes
    what is open *and lists it*, and `weakref.finalize`'s, registered on
    the first `finalize` anyone creates, which runs the same finalizers
    silently. The list is printed only when something created a
    `finalize` before pypdfium2 was imported, so `destroy_lib` runs first
    - which is what kennis's command line does. The anchor stands in for
    that earlier import."""
    pdf = a_hyphenated_pdf(tmp_path / "broken.pdf")
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import gc, sys, weakref; from pathlib import Path; gc.disable();"
            "anchor = type('Anchor', (), {})(); weakref.finalize(anchor, int);"
            "from kennis.engine.corpus.textlayer import read_text_layer;"
            "read_text_layer(Path(sys.argv[1]))",
            str(pdf),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "still open" not in completed.stderr


def test_mineru_output_is_normalised_markdown(tmp_path: Path):
    """MinerU writes tables as raw HTML - 15% of one paper's stored
    characters. What reaches the corpus must be markdown, so this goes
    through the converter's own post-processing rather than calling the
    normaliser directly."""
    from kennis.engine.corpus.converters import MineruConverter

    source = a_hyphenated_pdf(tmp_path / "paper.pdf")
    raw = "<table><tr><td>Cores</td><td>Time</td></tr></table> and x<sup>2</sup>"

    finished, _ = MineruConverter()._finish({source: raw})

    assert "<table>" not in finished[source]
    assert "<sup>" not in finished[source]
    assert "| Cores | Time |" in finished[source]
    assert "x^2" in finished[source]


def test_the_repair_can_be_switched_off(tmp_path: Path):
    """`conversion.repair_ligatures`. Off means the converter reports no
    repairs at all, not zero repairs it tried to make."""
    from kennis.engine.corpus.converters import MineruConverter

    off = MineruConverter(repair_ligatures=False)
    on = MineruConverter(repair_ligatures=True)
    pdf = a_hyphenated_pdf(tmp_path / "paper.pdf")
    damaged = {pdf: "the efects differ"}

    assert off._repair(dict(damaged)).ligatures == {}

    repaired = dict(damaged)
    counts = on._repair(repaired)
    assert counts.ligatures == {pdf: 1}
    assert repaired[pdf] == "the effects differ"


def test_a_converted_pdf_has_its_letter_spaced_headings_rejoined(tmp_path: Path):
    """Through the converter's own repair (#776), with the PDF's words
    keeping a name the English word list would split."""
    from kennis.engine.corpus.converters import MineruConverter
    from misreporting_pdf import a_misreporting_pdf

    pdf = a_misreporting_pdf(
        tmp_path / "paper.pdf", [("Helvetica", "The MIGHTEE survey data")], {}
    )
    converted = {pdf: "## T H E M I G H T E E DATA\n\nThe MIGHTEE survey data.\n"}

    counts = MineruConverter()._repair(converted)

    assert converted[pdf] == "## THE MIGHTEE DATA\n\nThe MIGHTEE survey data.\n"
    assert counts.headings_rejoined == {pdf: 1}


def test_a_converted_pdf_has_its_dropped_symbols_named(tmp_path: Path):
    """Through the converter's own repair, so the symbols are restored on
    the way into the corpus and not only by the function on its own (#776),
    and before the ligature repair, which then sees whole words."""
    from kennis.engine.corpus.converters import MineruConverter
    from misreporting_pdf import a_misreporting_pdf

    pdf = a_misreporting_pdf(
        tmp_path / "paper.pdf",
        [("Helvetica", "the number of polarisations, `t the integration time")],
        {"Helvetica": {16: "Delta1"}},
    )
    converted = {pdf: "polarisations, \x10t the integration time \x11"}

    counts = MineruConverter(repair_ligatures=False)._repair(converted)

    assert converted[pdf] == "polarisations, \u2206t the integration time \ufffd"
    assert (counts.symbols_restored, counts.symbols_unnamed) == ({pdf: 1}, {pdf: 1})


# ---------------------------------------------------------------------------
# Finding mineru where kennis's own installation put it
# ---------------------------------------------------------------------------


def an_interpreter_with(directory: Path, *names: str) -> Path:
    """A directory standing in for the `bin/` of the venv kennis runs from.

    `.exe` on Windows, because `shutil.which` only finds a name carrying
    one of PATHEXT's suffixes there - and a real tool venv holds
    `Scripts\\mineru.exe` beside `python.exe`, so the fixture was the
    POSIX-shaped one, not kennis.
    """
    suffix = ".exe" if os.name == "nt" else ""
    directory.mkdir(parents=True, exist_ok=True)
    interpreter = directory / f"python{suffix}"
    interpreter.write_text("", encoding="utf-8")
    for name in names:
        beside = directory / f"{name}{suffix}"
        beside.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        beside.chmod(0o755)
    return interpreter


def test_mineru_is_found_beside_the_interpreter_when_it_is_not_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_mineru: None
):
    """**Reported from a real install.**

    `uv tool install kennis` installs mineru into the tool's own
    virtual environment and links only *kennis's* entry point into
    `~/.local/bin` - it says so itself: `Installed 1 executable: kennis`. So
    `~/.local/share/uv/tools/kennis/bin/mineru` exists, is never on PATH, and
    a PATH-only check reports mineru as missing on a machine that has just
    installed it.

    The interpreter running kennis is inside that same environment, so its
    directory is where to look first.
    """
    interpreter = an_interpreter_with(tmp_path / "toolvenv" / "bin", "mineru-kit")
    monkeypatch.setattr(sys, "executable", str(interpreter))

    assert MineruConverter().is_available()


def test_mineru_on_path_is_still_found(tmp_path: Path, fake_mineru: Path):
    """The control. A mineru installed separately, reached the ordinary way,
    must keep working - the interpreter's own directory is a first place to
    look, not a replacement."""
    assert MineruConverter().is_available()


def test_mineru_that_is_nowhere_is_still_reported_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_mineru: None
):
    """The second control, so the first two are not passing for free."""
    interpreter = an_interpreter_with(tmp_path / "bare" / "bin")
    monkeypatch.setattr(sys, "executable", str(interpreter))

    assert not MineruConverter().is_available()


def test_the_run_invokes_the_mineru_it_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_mineru: None
):
    """Finding it is not enough: the subprocess must be given the path, or it
    resolves the bare name against PATH again and fails there."""
    beside = tmp_path / "toolvenv" / "bin"
    interpreter = an_interpreter_with(beside, "mineru-kit")
    monkeypatch.setattr(sys, "executable", str(interpreter))

    invoked: list[list[str]] = []

    def record(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        invoked.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("kennis.engine.corpus.converters._run_as_group", record)
    MineruConverter().convert([a_pdf(tmp_path / "paper.pdf")])

    assert invoked, "mineru was never run"
    # The file, not the spelling: on Windows `shutil.which` returns the name
    # with PATHEXT's case, `mineru.EXE`, for the `mineru.exe` it found.
    found = next(path for path in beside.iterdir() if path.stem == "mineru-kit")
    assert Path(invoked[0][0]).samefile(found)


def test_the_install_hint_matches_how_kennis_was_installed(
    monkeypatch: pytest.MonkeyPatch,
):
    """Brian, on the hint he was given: "It should say to install
    kennis[mineru]".

    `uv sync` is right in a source checkout and meaningless to somebody who
    installed the tool - there is no project to sync. An error names the
    command that resolves it, so which command that is depends on which of
    the two they are. Since #423 mineru is in the base install, so neither
    names an extra: the remedy is to install kennis again.
    """
    monkeypatch.setattr(converters, "_from_source_checkout", lambda: True)
    assert MineruConverter().install_hint() == "uv sync"

    monkeypatch.setattr(converters, "_from_source_checkout", lambda: False)
    assert MineruConverter().install_hint() == "uv tool install --reinstall kennis"


def test_this_checkout_is_recognised_as_one():
    """The detection itself, against the tree the tests are running in."""
    assert converters._from_source_checkout()


def test_a_mineru_on_path_wins_over_the_one_beside_the_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_mineru: Path
):
    """Found by making the mistake. Looking beside the interpreter *first*
    made every test that substitutes a fake mineru run the real one instead,
    for thirty-two seconds.

    Prepending to PATH is how a person chooses one build of a tool over
    another. The interpreter's own directory is a fallback for when PATH has
    no answer, which is the tool-install case and nothing wider.
    """
    beside = tmp_path / "toolvenv" / "bin"
    interpreter = an_interpreter_with(beside, "mineru-kit")
    monkeypatch.setattr(sys, "executable", str(interpreter))

    assert converters._executable("mineru-kit") != str(beside / "mineru-kit")
    assert converters._executable("mineru-kit") == shutil.which("mineru-kit")


def test_an_installed_copy_is_not_taken_for_a_checkout(tmp_path: Path):
    """The branch an injection found untested.

    `test_the_install_hint_matches_how_kennis_was_installed` patches the
    predicate to exercise both hints, and `test_this_checkout_is_recognised_
    as_one` covers the true case - so a predicate that returned True for
    everything passed the whole suite, and every installed user would be told
    to sync a project they do not have. Concern #179 is the same lesson from
    the other side.
    """
    venv = tmp_path / "lib" / "python3.12"
    (venv / "site-packages" / "kennis").mkdir(parents=True)

    assert not converters._is_source_checkout(venv)


def test_a_checkout_is_recognised_by_its_layout(tmp_path: Path):
    """A pyproject alone is not enough: any project has one, and kennis could
    be installed into a venv that happens to sit inside another project."""
    (tmp_path / "pyproject.toml").write_text('name = "kennis"\n', encoding="utf-8")
    assert not converters._is_source_checkout(tmp_path)

    (tmp_path / "src" / "kennis").mkdir(parents=True)
    assert converters._is_source_checkout(tmp_path)


@pytest.mark.parametrize(
    "name",
    [
        # Brian's file (#3): the cut at 40 lands on the space after "Dying".
        "LHW Mortality Book Review Dlamini Dying For Freedom August 2026.pdf",
        f"{'a' * 39}. and then more.pdf",
        f"{'b' * 38} . .more.pdf",
    ],
)
def test_a_staged_name_does_not_end_in_a_space_or_a_dot(tmp_path: Path, name: str):
    """MinerU names its output folder by the staged stem, and Windows drops
    a trailing space or dot from a folder it creates, so MinerU then looked
    for a folder that was not there (#3)."""
    from kennis.engine.portable import portability_problem

    staged_dir = tmp_path / "input"
    staged_dir.mkdir()

    stem = next(iter(_stage([a_pdf(tmp_path / name)], staged_dir)))

    problem = portability_problem(stem)
    assert problem is None or problem.kind != "ends-in-dot-or-space", stem


def test_a_staged_name_leaves_room_under_the_windows_path_limit(tmp_path: Path):
    """MinerU writes the staged stem into its output path twice; a long
    filename pushed that past the 260 characters Windows opens."""
    source = a_pdf(tmp_path / f"{'a-very-long-paper-title-' * 10}.pdf")
    staged_dir = tmp_path / "input"
    staged_dir.mkdir()

    stem = next(iter(_stage([source], staged_dir)))
    windows_temp = "C:\\Users\\someone\\AppData\\Local\\Temp\\kennis-mineru-abcdefgh"
    deepest = f"{windows_temp}\\output\\{stem}\\hybrid_auto\\{stem}_content_list.json"

    assert len(deepest) < 260


def test_a_failed_run_names_the_quality_and_device_it_ran_with(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Which settings a failed conversion ran under (Brian, 2026-11-25):
    a textbook that failed on the graphics card converted with it free."""
    from kennis.engine.corpus.converters import MineruOptions

    monkeypatch.setenv("MINERU_FAKE_SKIP", "doomed")
    monkeypatch.setenv("MINERU_FAKE_EXIT", "1")

    with pytest.raises(ConversionFailed) as raised:
        MineruConverter(MineruOptions(quality="fast", device="gpu")).convert(
            [a_pdf(tmp_path / "doomed.pdf")]
        )

    assert "conversion.quality fast" in str(raised.value)
    assert "conversion.device gpu" in str(raised.value)


@pytest.mark.parametrize(
    ("device", "advised"), [("auto", True), ("gpu", True), ("cpu", False)]
)
def test_a_graphics_card_fault_says_what_to_try(
    fake_mineru: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    device: Device,
    advised: bool,
) -> None:
    """#696's words, from MinerU 4 on WebGPU."""
    from kennis.engine.corpus.converters import MineruOptions

    monkeypatch.setenv("MINERU_FAKE_SKIP", "doomed")
    monkeypatch.setenv("MINERU_FAKE_EXIT", "1")
    monkeypatch.setenv(
        "MINERU_FAKE_ERROR", "WebGPU: Invalid buffer due to a previous error"
    )

    with pytest.raises(ConversionFailed) as raised:
        MineruConverter(MineruOptions(device=device)).convert(
            [a_pdf(tmp_path / "doomed.pdf")]
        )

    said = str(raised.value)
    assert f"conversion.device {device}" in said
    assert ("set conversion.device to cpu" in said) is advised
    # The fact a front end offers the same add on the CPU by (#745).
    assert isinstance(raised.value, GraphicsCardFailed) is advised


@pytest.mark.parametrize(
    ("error", "on_card"),
    [("WebGPU: Invalid buffer due to a previous error", True), ("encrypted", False)],
)
def test_a_run_that_converted_some_says_whether_the_card_failed(
    fake_mineru: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: str,
    on_card: bool,
) -> None:
    from kennis.engine.corpus.converters import MineruOptions

    monkeypatch.setenv("MINERU_FAKE_SKIP", "doomed")
    monkeypatch.setenv("MINERU_FAKE_EXIT", "1")
    monkeypatch.setenv("MINERU_FAKE_ERROR", error)

    batch = MineruConverter(MineruOptions(device="auto")).convert(
        [a_pdf(tmp_path / "doomed.pdf"), a_pdf(tmp_path / "fine.pdf")]
    )

    assert [path.name for path in batch.markdown] == ["fine.pdf"]
    assert batch.graphics_fault is on_card
