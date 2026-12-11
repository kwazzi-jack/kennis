"""`kennis service`: see the process that owns the corpus, follow its
tasks, or stop it.

Milestone 14. The service starts itself when a command or a window needs
it and stops itself when idle, so none of these is needed in ordinary use;
they are for a person who wants to know what is running, to follow a task
they stopped watching (Ctrl-Z, or Ctrl-C twice), or to end the service
before a reinstall.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import click

from kennis.cli import display
from kennis.cli.group import KennisGroup
from kennis.cli.sink import DisplaySink, say_waiting
from kennis.client import connection
from kennis.client.calls import Started, task, unfinished_tasks, watch
from kennis.client.process import hello, stop_service
from kennis.context import existing_corpus
from kennis.protocol.record import find_service

if TYPE_CHECKING:
    import httpx


@click.group(name="service", cls=KennisGroup)
def service_group() -> None:
    """The kennis service that owns this corpus while it runs."""


@service_group.command(name="status")
def status_command() -> None:
    """Whether the service runs for this corpus, where it listens, and the
    tasks it has not finished.

    The address is printed without its token: the token is in the
    service's record, readable by this account alone.
    """
    from kennis.render.words import JOB_KINDS, SERVICE_NOT_RUNNING, service_running

    corpus_root = existing_corpus().corpus_root
    record = find_service(corpus_root)
    if record is None:
        # A colon, or the verb and the sentence ran together as "Stopped no
        # kennis service is running" (trial 15.x, #726).
        display.operation("Stopped:", SERVICE_NOT_RUNNING)
        return
    started = record.started.strftime("%Y-%m-%d %H:%M")
    display.operation("Running", service_running(record.pid, started, record.version))
    display.detail("+", record.address)
    answered = hello(record)
    if answered is None:
        display.warning("it holds the corpus and does not answer")
        return
    if not answered.get("busy"):
        return
    for unfinished in unfinished_tasks(connection.to_the_running_service(corpus_root)):
        name = JOB_KINDS.get(unfinished.kind, unfinished.kind)
        display.detail("~", f"{name}, {unfinished.state}")
        display.next_step(f"kennis service watch {unfinished.id}")


@service_group.command(name="watch")
@click.argument("task_id", metavar="[TASK]", required=False)
def watch_command(task_id: str | None) -> None:
    """Follow a task to its end: one a command stopped watching, after Ctrl-Z
    or a second Ctrl-C. With no TASK, the one the service is running or has
    queued. Ctrl-C here cancels it."""
    from kennis.render.words import JOB_KINDS

    link = connection.to_the_running_service(existing_corpus().corpus_root)
    if task_id is None:
        task_id = _the_unfinished_task(link)
    followed = task(link, task_id)

    say_waiting(Started(job=task_id))
    with DisplaySink() as shown:
        watch(link, task_id, returns=object, events=shown, on_waiting=say_waiting)
    display.operation("Finished", JOB_KINDS.get(followed.kind, followed.kind).lower())


def _the_unfinished_task(link: httpx.Client) -> str:
    """The one task queued or running, for a watch that named none (#717).

    Several are refused rather than the oldest chosen: the one a person
    stopped watching need not be the oldest, and following another would
    report the wrong task's end as theirs.
    """
    from kennis.engine.errors import InputError

    unfinished = unfinished_tasks(link)
    if len(unfinished) == 1:
        return unfinished[0].id
    if not unfinished:
        raise InputError(
            "no task is queued or running in the kennis service",
            resolution="kennis service status",
        )
    raise InputError(
        f"{len(unfinished)} tasks are unfinished, so name the one to follow",
        resolution="kennis service status",
    )


@service_group.command(name="stop")
def stop_command() -> None:
    """Stop the service, unless it is running a task.

    A task stopped part way keeps nothing of what it did, so the service
    refuses rather than throw that work away, and keeps running.
    """
    from kennis.render.words import SERVICE_NOT_RUNNING

    corpus_root = existing_corpus().corpus_root
    record = find_service(corpus_root)
    if record is None:
        display.operation("Stopped nothing:", SERVICE_NOT_RUNNING)
        return
    stop_service(corpus_root, record)
    display.operation("Stopped", f"the kennis service, process {record.pid}")


__all__ = ["service_group"]
