"""A write a front end runs inside its request is still a task in the
register, so Activity lists it as it lists the command line's (#733)."""

from __future__ import annotations

import pytest

from kennis.engine.errors import InputError
from kennis.engine.events import EventSink
from kennis.service.jobs import Jobs


def test_it_answers_what_the_work_answered_and_is_listed_done():
    jobs = Jobs()

    answered = jobs.run_here("remove", lambda events: "the document")

    assert answered == "the document"
    (job,) = jobs.recent()
    assert (job.kind, job.state, job.result, job.failed) == (
        "remove",
        "done",
        "the document",
        False,
    )


def test_a_refusal_is_raised_to_the_caller_and_listed_as_failed():
    jobs = Jobs()
    refusal = InputError("no such document", resolution=None)

    def refused(events: EventSink) -> None:
        raise refusal

    with pytest.raises(InputError) as raised:
        jobs.run_here("remove", refused)

    assert raised.value is refusal
    (job,) = jobs.recent()
    assert job.failed and job.error is refusal


def test_it_counts_as_unfinished_while_it_runs():
    """So Quit and the idle timer do not end the service under it."""
    jobs = Jobs()
    seen: list[int] = []

    jobs.run_here("restore", lambda events: seen.append(len(jobs.unfinished())))

    assert seen == [1]
    assert jobs.unfinished() == []
