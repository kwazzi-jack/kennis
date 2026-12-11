"""A connection to the corpus's service (14c).

`connect` is the one place a client reaches the service: it makes sure the
service runs and returns an HTTP client bound to its API and token. Tests
replace it, for every test, with one bound to an application in the test's
own process (`tests/in_process.py`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import httpx

from kennis.client.process import ensure_service, hello
from kennis.protocol.record import ServiceRecord, find_service
from kennis.protocol.wire import API_VERSION

# A read waits for the service's answer however long a search takes the
# first time, when the model loads; a job's events stream for as long as
# the job runs. Connecting is the part that should be quick.
_TIMEOUT: Final = httpx.Timeout(connect=10.0, read=None, write=60.0, pool=10.0)


def connect(corpus_root: Path) -> httpx.Client:
    """An HTTP client for the service that owns the corpus at `corpus_root`."""
    return attached(ensure_service(corpus_root))


def to_the_running_service(corpus_root: Path) -> httpx.Client:
    """The service that holds the corpus now, whichever build started it,
    and one started by `connect` when none does.

    For the commands that manage the service. `connect` waits for a busy
    service of another build to finish before replacing it, and that wait
    held `service watch` and `service status` too - the commands that
    name the task and, by Ctrl-C while watching, cancel it (#763).
    """
    record = find_service(corpus_root)
    if record is not None and hello(record) is not None:
        return attached(record)
    return connect(corpus_root)


def attached(record: ServiceRecord) -> httpx.Client:
    """An HTTP client bound to the service `record` names."""
    return httpx.Client(
        base_url=f"{record.address}api/{API_VERSION}/",
        headers={"Authorization": f"Bearer {record.token}"},
        timeout=_TIMEOUT,
    )


__all__ = ["attached", "connect", "to_the_running_service"]
