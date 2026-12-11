"""`service status` and `service watch` reach a busy service of another
build, rather than waiting to replace it (concern #763).

Brian, 2026-12-11, after reinstalling kennis from a dev tag while a task
ran in the service the earlier installation started: `kennis service
watch` printed that it was waiting for the task to finish before replacing
the service, and waited. So did `status`. The task was the one thing whose
end would release them, and `watch` - Ctrl-C there cancels it - was the
one command that could end it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner

from in_process import InProcessServices
from kennis import __version__
from kennis.cli.__main__ import main
from kennis.client import connection
from kennis.engine.errors import ServiceBusy
from kennis.protocol.record import ServiceRecord
from kennis.render.words import waiting_for_another_version

RECORD = ServiceRecord(
    address="http://127.0.0.1:1/",
    token="token",
    pid=1,
    started=datetime(2026, 12, 11, 11, 37, tzinfo=UTC),
    version=__version__,
    corpus="/corpus",
)


@pytest.fixture
def busy_of_another_build(monkeypatch: pytest.MonkeyPatch) -> None:
    """A busy service of the same version, from an earlier installation.
    `ensure_service` would wait for it for ever, so here it refuses."""
    monkeypatch.setattr(connection, "find_service", lambda root: RECORD)
    monkeypatch.setattr(
        connection,
        "hello",
        lambda record: {"kennis": __version__, "build": "earlier", "busy": True},
    )

    def never(corpus_root: Path) -> ServiceRecord:
        raise AssertionError("waited to replace a busy service")

    monkeypatch.setattr(connection, "ensure_service", never)


def test_the_running_service_is_reached_whatever_its_build(
    busy_of_another_build: None, tmp_path: Path
) -> None:
    link = connection.to_the_running_service(tmp_path)

    assert str(link.base_url).startswith(RECORD.address)
    assert link.headers["Authorization"] == f"Bearer {RECORD.token}"


def test_with_no_service_running_one_is_started(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The control: nothing to reach, so `connect` starts one as before."""
    monkeypatch.setattr(connection, "find_service", lambda root: None)
    started: list[Path] = []

    def connect(corpus_root: Path) -> object:
        started.append(corpus_root)
        return object()

    monkeypatch.setattr(connection, "connect", connect)

    connection.to_the_running_service(tmp_path)

    assert started == [tmp_path]


@pytest.fixture
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "corpus"
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(root))
    assert CliRunner().invoke(main, ["corpus", "init"]).exit_code == 0
    return root


def test_watch_reaches_the_busy_service_without_waiting(
    busy_of_another_build: None,
    corpus: Path,
    service_in_this_process: InProcessServices,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Attached to the in-process service, which runs no task: the answer
    is that nothing is running, not a wait."""
    monkeypatch.setattr(
        connection,
        "attached",
        lambda record: service_in_this_process.connect(corpus),
    )

    # The suite's own `connect` reaches the in-process service at once; the
    # real one waits for the busy service, which is what must not be used.
    def waits(corpus_root: Path) -> object:
        raise AssertionError("waited to replace a busy service")

    monkeypatch.setattr(connection, "connect", waits)

    result = CliRunner().invoke(main, ["service", "watch"])

    said = " ".join(result.output.split())
    waiting = waiting_for_another_version(__version__, __version__)
    assert " ".join(waiting.split()) not in said
    assert "no task is queued or running" in said


def test_a_refused_stop_names_the_command_that_follows_and_cancels() -> None:
    assert ServiceBusy().resolution == "kennis service watch"
    assert "Ctrl-C" in str(ServiceBusy())


def test_the_waiting_line_does_not_point_at_a_command_that_waits_too(
    busy_of_another_build: None,
) -> None:
    """The line every other command prints while it waits names the way
    out: `kennis service watch`, which now reaches the busy service."""
    said = waiting_for_another_version(__version__, __version__)

    assert "kennis service watch" in said
