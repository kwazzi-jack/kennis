"""The command line's end of the engine's event stream.

Design section 14: **the report is not the log.** One stream, two
subscribers, and the whole difference between them is filtering.

| subscriber | sees | does |
|---|---|---|
| `LogSink` | every event | writes all of it |
| `DisplaySink` | every event | draws the bar, surfaces diagnostics, nothing else |

That asymmetry is the argument for a stream over a progress callback. The log
has to record what the report leaves out - which fifteen documents were
skipped and why each one, rather than the count - and with a stream that is a
difference in what each subscriber ignores rather than a second set of
instrumentation in the engine.

**The per-item lines are not streamed.** They are printed afterwards, from
the report, through `display.details`, which caps them. A docs add of three
hundred pages would otherwise print three hundred lines above the summary
that was the answer to the question. The log keeps all three hundred.
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator
from types import TracebackType
from typing import TYPE_CHECKING, Final

from kennis.cli import display
from kennis.client.calls import Notice, Started
from kennis.engine.events import (
    FETCH_MODEL,
    Diagnostic,
    Event,
    ItemFinished,
    ItemStarted,
    OperationFinished,
    Outcome,
    Progress,
    Severity,
)
from kennis.logs import FanOut, LogSink
from kennis.protocol.progress import Began, Queued
from kennis.render.diagnostics import describe_diagnostic
from kennis.render.words import fetching_model, progress_label

if TYPE_CHECKING:
    pass

# The column glyph each outcome prints under. Layout rather than wording, so
# it lives here and not in `render/`: `display.detail` colours by the marker,
# and what a reader scans down is one character in the same column every time.
_MARKERS: Final[dict[Outcome, str]] = {
    Outcome.ADDED: "+",
    Outcome.REMOVED: "-",
    Outcome.CHANGED: "~",
    Outcome.UNCHANGED: "=",
    Outcome.SKIPPED: ">",
    Outcome.FAILED: "!",
}


def marker_for(outcome: Outcome) -> str:
    """The detail marker one outcome prints under."""
    return _MARKERS[outcome]


class DisplaySink:
    """What the person running the command sees while it runs.

    `ItemStarted` and `ItemFinished` print no line: an item's outcome is
    reported afterwards from the report, where it can be counted and capped,
    and while a bar is open they only name what it is working on. The
    exception is a model fetch, which no later report line accounts for.

    The bar is opened on the first `Progress` rather than up front, so a
    command that turns out to have nothing to do does not flash one. That is
    what the `ExitStack` is for, and why this has a lifetime. Under it the
    bar names the item of the latest item event, started or finished: a
    count alone said nothing through a minute of one paper's conversion.
    """

    def __init__(self) -> None:
        self._stack = contextlib.ExitStack()
        self._advance: display.ProgressUpdate | None = None
        self._item: str | None = None

    def __enter__(self) -> DisplaySink:
        return self

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._close()

    def emit(self, event: Event) -> None:
        match event:
            case ItemStarted(operation=operation) if operation == FETCH_MODEL:
                # The one `ItemStarted` shown. A model fetch is a
                # precondition of the operation rather than one of its items,
                # so no later report line accounts for it - and it is sixty
                # seconds of apparent silence if nothing says what it is.
                display.operation("Downloading", fetching_model(event.item))
            case ItemStarted(item=item) | ItemFinished(item=item):
                self._in_hand(item)
            case Progress():
                self._progress(event)
            case Diagnostic():
                self._diagnostic(event)
            case OperationFinished():
                # The bar has to go before the operation line is printed, or
                # the line lands above a bar that then erases itself and
                # takes the cursor position with it.
                self._close()

    def _progress(self, event: Progress) -> None:
        if self._advance is None:
            self._advance = self._stack.enter_context(
                display.progress_bar(progress_label(event.operation), event.total)
            )
            if self._item is not None:
                self._advance(item=self._item)
        self._advance(event.completed, event.total)

    def _in_hand(self, item: str) -> None:
        # Kept while no bar is open, because an add names its item before
        # its first `Progress`.
        self._item = item
        if self._advance is not None:
            self._advance(item=item)

    @staticmethod
    def _diagnostic(event: Diagnostic) -> None:
        """Live, not held until the end.

        A diagnostic is the engine saying something is off while it carries
        on; holding it until the report would put it after the operation it
        is about, which is where a reader has stopped looking.
        """
        said = describe_diagnostic(event.detail)
        match event.severity:
            case Severity.ERROR:
                display.failure(said)
                if event.resolution:
                    display.remedy(event.resolution)
                return
            case Severity.WARNING:
                display.note(said)
            case Severity.HINT:
                display.hint(said)
        if event.resolution:
            display.hint(event.resolution)

    def _close(self) -> None:
        self._stack.close()
        self._stack = contextlib.ExitStack()
        self._advance = None
        self._item = None


@contextlib.contextmanager
def reporting() -> Iterator[FanOut]:
    """The sink a command hands to the engine, for as long as it runs."""
    with DisplaySink() as shown:
        yield FanOut(shown, LogSink())


def say_waiting(news: Notice) -> None:
    """A task asked for behind others says so before it begins (14b): the
    service runs one write at a time in a lane, and silence while one waits
    reads as a hang. A task begun names its keys under its bar."""
    from kennis.render.words import WAITING, task_keys, waiting_behind

    match news:
        case Queued():
            display.operation(WAITING, waiting_behind(news.behind, news.ahead))
        case Started():
            display.set_task_keys(task_keys(news.job, windows=sys.platform == "win32"))
        case Began():
            return
