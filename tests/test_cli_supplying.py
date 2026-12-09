"""The command line asks for a paper kennis could not fetch (Brian, 2026-10-26).

After `corpus sync` or `corpus add -l` has finished, and only on a terminal,
each paper with no open copy is named with its page and a word about
institutional access, and a path is asked for. An empty answer skips it, an
interrupt stops asking. A pipe is never asked anything.

The service is not what is tested here, so the client calls are replaced,
and the terminal is stood in for by `supplying`'s two seams.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from click.testing import CliRunner

import kennis.cli.supplying as supplying
from kennis.cli.__main__ import main
from kennis.cli.exits import ExitStatus
from kennis.client import api
from kennis.client.api import Written
from kennis.engine.corpus.add import AddOptions, AddOutcome, AddReport
from kennis.engine.corpus.sync import CorpusSync
from kennis.engine.events import Outcome
from kennis.engine.refusals import (
    NoArxivText,
    NoPublisherText,
    Quoted,
    Refusal,
    wanted_paper,
)

DOI = "10.48479/bhpj-nz95"
BEHIND_A_PUBLISHER = NoPublisherText(kind="doi", value=DOI)

type Answer = str | BaseException


@pytest.fixture
def run() -> CliRunner:
    return CliRunner()


@pytest.fixture
def corpus(run: CliRunner) -> None:
    assert run.invoke(main, ["corpus", "init"]).exit_code == 0


@pytest.fixture
def downloaded(tmp_path: Path) -> Path:
    path = tmp_path / "maccagni.pdf"
    path.write_bytes(b"%PDF-1.4 fake\n")
    return path


def a_terminal(monkeypatch: pytest.MonkeyPatch, answers: Sequence[Answer]) -> list[str]:
    """Standard input and output are a terminal, and the person types
    `answers` in turn; an exception is raised as typing it would be."""
    asked: list[str] = []
    replies: Iterator[Answer] = iter(answers)

    def read_path(message: str) -> str:
        asked.append(message)
        reply = next(replies)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr(supplying, "interactive", lambda: True)
    monkeypatch.setattr(supplying, "read_path", read_path)
    return asked


def a_sync_that_could_not_fetch(
    monkeypatch: pytest.MonkeyPatch, why: Sequence[tuple[str, Refusal]]
) -> None:
    result = CorpusSync(
        actions=(),
        counts={},
        deferred=(),
        copied=(),
        failed=tuple(address for address, _ in why),
        why=tuple(why),
    )

    def synced(root: Path, **kwargs: object) -> Written[CorpusSync]:
        return Written(result=result, restored=[])

    monkeypatch.setattr(api, "sync_corpus", synced)


def added_report(identifier: str, refusal: Refusal | None = None) -> AddReport:
    outcome = Outcome.ADDED if refusal is None else Outcome.FAILED
    return AddReport(
        outcomes=[AddOutcome(identifier=identifier, outcome=outcome, refusal=refusal)],
        elapsed_seconds=0.0,
    )


def supplied_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Path]]:
    calls: list[tuple[str, Path]] = []

    def supply(
        root: Path, address: str, path: Path, **kwargs: object
    ) -> Written[AddReport]:
        calls.append((address, path))
        return Written(result=added_report(str(path)), restored=[])

    monkeypatch.setattr(api, "supply_paper", supply)
    return calls


# ---------------------------------------------------------------------------
# After a sync
# ---------------------------------------------------------------------------


def test_a_sync_asks_for_each_paper_it_could_not_fetch(
    run: CliRunner, corpus: None, monkeypatch: pytest.MonkeyPatch, downloaded: Path
):
    a_sync_that_could_not_fetch(monkeypatch, [(f"doi:{DOI}", BEHIND_A_PUBLISHER)])
    asked = a_terminal(monkeypatch, [str(downloaded)])
    calls = supplied_calls(monkeypatch)

    result = run.invoke(main, ["corpus", "sync"])

    assert result.exit_code == 0, result.output
    assert len(asked) == 1
    assert f"https://doi.org/{DOI}" in result.output
    assert "institution" in result.output
    assert calls == [(f"doi:{DOI}", downloaded.resolve())]


def test_an_empty_answer_skips_the_paper(
    run: CliRunner, corpus: None, monkeypatch: pytest.MonkeyPatch
):
    a_sync_that_could_not_fetch(monkeypatch, [(f"doi:{DOI}", BEHIND_A_PUBLISHER)])
    a_terminal(monkeypatch, [""])
    calls = supplied_calls(monkeypatch)

    result = run.invoke(main, ["corpus", "sync"])

    # Everything a sync could do was done, and the pack is still not
    # whole (Brian, 2026-11-27).
    assert result.exit_code == ExitStatus.INCOMPLETE, result.output
    assert calls == []
    assert "skipped" in result.output


def test_a_path_that_is_not_a_file_is_asked_again(
    run: CliRunner,
    corpus: None,
    monkeypatch: pytest.MonkeyPatch,
    downloaded: Path,
    tmp_path: Path,
):
    a_sync_that_could_not_fetch(monkeypatch, [(f"doi:{DOI}", BEHIND_A_PUBLISHER)])
    asked = a_terminal(monkeypatch, [str(tmp_path / "nothing.pdf"), str(downloaded)])
    calls = supplied_calls(monkeypatch)

    result = run.invoke(main, ["corpus", "sync"])

    assert result.exit_code == 0, result.output
    assert len(asked) == 2
    assert calls == [(f"doi:{DOI}", downloaded.resolve())]


def test_a_path_in_quotes_is_the_path(
    run: CliRunner,
    corpus: None,
    monkeypatch: pytest.MonkeyPatch,
    downloaded: Path,
):
    """Windows Explorer's "Copy as path" wraps it in double quotes (#4)."""
    a_sync_that_could_not_fetch(monkeypatch, [(f"doi:{DOI}", BEHIND_A_PUBLISHER)])
    asked = a_terminal(monkeypatch, [f'"{downloaded}"'])
    calls = supplied_calls(monkeypatch)

    result = run.invoke(main, ["corpus", "sync"])

    assert result.exit_code == 0, result.output
    assert len(asked) == 1
    assert calls == [(f"doi:{DOI}", downloaded.resolve())]


def test_an_interrupt_stops_asking_about_the_rest(
    run: CliRunner, corpus: None, monkeypatch: pytest.MonkeyPatch
):
    a_sync_that_could_not_fetch(
        monkeypatch,
        [
            (f"doi:{DOI}", BEHIND_A_PUBLISHER),
            (
                "arxiv:2511.10785",
                NoArxivText(named="2511.10785", arxiv_id="2511.10785"),
            ),
        ],
    )
    asked = a_terminal(monkeypatch, [KeyboardInterrupt()])
    calls = supplied_calls(monkeypatch)

    result = run.invoke(main, ["corpus", "sync"])

    # The interrupt stopped the asking, not the sync, which had finished.
    assert result.exit_code == ExitStatus.INCOMPLETE, result.output
    assert len(asked) == 1
    assert calls == []


def test_a_sync_off_a_terminal_asks_nothing(
    run: CliRunner, corpus: None, monkeypatch: pytest.MonkeyPatch
):
    a_sync_that_could_not_fetch(monkeypatch, [(f"doi:{DOI}", BEHIND_A_PUBLISHER)])
    asked = a_terminal(monkeypatch, [])
    monkeypatch.setattr(supplying, "interactive", lambda: False)
    calls = supplied_calls(monkeypatch)

    result = run.invoke(main, ["corpus", "sync"])

    # A pipeline is told by the status, as a person is by the prompt.
    assert result.exit_code == ExitStatus.INCOMPLETE, result.output
    assert asked == []
    assert calls == []
    # The way out is still said, for a pipeline that is never asked.
    assert "--identifier" in result.output


def test_a_paper_refused_for_another_reason_is_not_asked_about(
    run: CliRunner, corpus: None, monkeypatch: pytest.MonkeyPatch
):
    """An unreachable host is not something a downloaded file answers; the
    next sync tries again."""
    a_sync_that_could_not_fetch(
        monkeypatch, [(f"doi:{DOI}", Quoted("the host did not answer"))]
    )
    asked = a_terminal(monkeypatch, [])

    result = run.invoke(main, ["corpus", "sync"])

    assert result.exit_code == ExitStatus.FAILED, result.output
    assert asked == []


def test_a_sync_whose_every_paper_was_supplied_exits_done(
    run: CliRunner, corpus: None, monkeypatch: pytest.MonkeyPatch, downloaded: Path
):
    a_sync_that_could_not_fetch(monkeypatch, [(f"doi:{DOI}", BEHIND_A_PUBLISHER)])
    a_terminal(monkeypatch, [str(downloaded)])
    supplied_calls(monkeypatch)

    result = run.invoke(main, ["corpus", "sync"])

    assert result.exit_code == ExitStatus.DONE, result.output


def test_a_supplied_file_whose_add_failed_leaves_the_sync_incomplete(
    run: CliRunner, corpus: None, monkeypatch: pytest.MonkeyPatch, downloaded: Path
):
    a_sync_that_could_not_fetch(monkeypatch, [(f"doi:{DOI}", BEHIND_A_PUBLISHER)])
    a_terminal(monkeypatch, [str(downloaded)])

    def refused(
        root: Path, address: str, path: Path, **kwargs: object
    ) -> Written[AddReport]:
        report = added_report(str(path), Quoted("the file has no text"))
        return Written(result=report, restored=[])

    monkeypatch.setattr(api, "supply_paper", refused)

    result = run.invoke(main, ["corpus", "sync"])

    assert result.exit_code == ExitStatus.INCOMPLETE, result.output


def test_a_failure_beside_a_skipped_paper_is_a_failure(
    run: CliRunner, corpus: None, monkeypatch: pytest.MonkeyPatch
):
    """The failure is the one a next run may not fix by itself being
    asked again; it outranks the paper waiting for a copy."""
    a_sync_that_could_not_fetch(
        monkeypatch,
        [
            (f"doi:{DOI}", BEHIND_A_PUBLISHER),
            ("arxiv:2511.10785", Quoted("the host did not answer")),
        ],
    )
    a_terminal(monkeypatch, [""])
    supplied_calls(monkeypatch)

    result = run.invoke(main, ["corpus", "sync"])

    assert result.exit_code == ExitStatus.FAILED, result.output


def test_a_failure_with_no_reason_recorded_is_a_failure(
    run: CliRunner, corpus: None, monkeypatch: pytest.MonkeyPatch
):
    """A fetch can fail with nothing the add could word - a conversion that
    crashed, say - and `failed` then names an address `why` does not."""
    result_of_sync = CorpusSync(
        actions=(),
        counts={},
        deferred=(),
        copied=(),
        failed=("arxiv:2511.10785",),
        why=(),
    )
    monkeypatch.setattr(
        api,
        "sync_corpus",
        lambda root, **kwargs: Written(result=result_of_sync, restored=[]),
    )

    result = run.invoke(main, ["corpus", "sync"])

    assert result.exit_code == ExitStatus.FAILED, result.output


# ---------------------------------------------------------------------------
# After an add
# ---------------------------------------------------------------------------


def test_an_add_asks_and_adds_the_file_as_the_persons_paper(
    run: CliRunner, corpus: None, monkeypatch: pytest.MonkeyPatch, downloaded: Path
):
    adds: list[tuple[str, list[str], AddOptions]] = []

    def add(
        root: Path,
        destination: str,
        identifiers: Sequence[str],
        options: AddOptions,
        **kwargs: object,
    ) -> Written[AddReport]:
        adds.append((destination, list(identifiers), options))
        if len(adds) == 1:
            return Written(result=added_report(DOI, BEHIND_A_PUBLISHER), restored=[])
        return Written(result=added_report(identifiers[0]), restored=[])

    monkeypatch.setattr(api, "add", add)
    a_terminal(monkeypatch, [str(downloaded)])

    result = run.invoke(main, ["corpus", "add", "-l", DOI])

    assert result.exit_code == 0, result.output
    assert len(adds) == 2
    destination, identifiers, options = adds[1]
    assert destination == "literature"
    assert identifiers == [str(downloaded.resolve())]
    assert options.identifier == DOI
    assert options.owner == "user"


def test_an_add_whose_paper_was_skipped_at_the_prompt_exits_non_zero(
    run: CliRunner, corpus: None, monkeypatch: pytest.MonkeyPatch
):
    """Skipped, the paper is still not added, so the refusal stands
    (Brian's trial, 2026-11-26); supplied, as above, it does not."""

    def add(
        root: Path,
        destination: str,
        identifiers: Sequence[str],
        options: AddOptions,
        **kwargs: object,
    ) -> Written[AddReport]:
        return Written(result=added_report(DOI, BEHIND_A_PUBLISHER), restored=[])

    monkeypatch.setattr(api, "add", add)
    a_terminal(monkeypatch, [""])

    result = run.invoke(main, ["corpus", "add", "-l", DOI])

    assert result.exit_code == 1, result.output


# ---------------------------------------------------------------------------
# An arXiv that could not be reached (Brian, 2026-12-09, #756)
# ---------------------------------------------------------------------------
#
# Neither arXiv source answered, so whether arXiv has the paper is not
# known: offline, or arXiv down. The next run fetches it by itself, so it
# is a failure a script retries, never a paper waiting for a person.

ARXIV_ID = "2511.10785"
UNREACHED = NoArxivText(named=f"arxiv:{ARXIV_ID}", arxiv_id=ARXIV_ID, unreached=True)
NO_RENDERING = NoArxivText(named=f"arxiv:{ARXIV_ID}", arxiv_id=ARXIV_ID)


def test_the_rule_wants_no_file_for_an_arxiv_that_was_not_reached():
    assert wanted_paper(UNREACHED) is None
    assert wanted_paper(NO_RENDERING) == ("arxiv", ARXIV_ID)


def test_a_sync_whose_arxiv_was_not_reached_fails_and_asks_nothing(
    run: CliRunner, corpus: None, monkeypatch: pytest.MonkeyPatch
):
    a_sync_that_could_not_fetch(monkeypatch, [(f"arxiv:{ARXIV_ID}", UNREACHED)])
    asked = a_terminal(monkeypatch, [])
    calls = supplied_calls(monkeypatch)

    result = run.invoke(main, ["corpus", "sync"])

    assert result.exit_code == ExitStatus.FAILED, result.output
    assert asked == []
    assert calls == []
    assert "once the network is back" in " ".join(result.output.split())


def test_a_sync_whose_arxiv_paper_has_no_rendering_still_asks(
    run: CliRunner, corpus: None, monkeypatch: pytest.MonkeyPatch, downloaded: Path
):
    """arXiv answered and has no text to give: only the reader's copy
    answers that, so the prompt stays."""
    a_sync_that_could_not_fetch(monkeypatch, [(f"arxiv:{ARXIV_ID}", NO_RENDERING)])
    asked = a_terminal(monkeypatch, [str(downloaded)])
    calls = supplied_calls(monkeypatch)

    result = run.invoke(main, ["corpus", "sync"])

    assert result.exit_code == ExitStatus.DONE, result.output
    assert len(asked) == 1
    assert calls == [(f"arxiv:{ARXIV_ID}", downloaded.resolve())]


def test_an_add_whose_arxiv_was_not_reached_asks_nothing(
    run: CliRunner, corpus: None, monkeypatch: pytest.MonkeyPatch
):
    adds: list[list[str]] = []

    def add(
        root: Path,
        destination: str,
        identifiers: Sequence[str],
        options: AddOptions,
        **kwargs: object,
    ) -> Written[AddReport]:
        adds.append(list(identifiers))
        return Written(result=added_report(ARXIV_ID, UNREACHED), restored=[])

    monkeypatch.setattr(api, "add", add)
    asked = a_terminal(monkeypatch, [])

    result = run.invoke(main, ["corpus", "add", "-l", ARXIV_ID])

    assert result.exit_code == ExitStatus.FAILED, result.output
    assert asked == []
    assert adds == [[ARXIV_ID]]
