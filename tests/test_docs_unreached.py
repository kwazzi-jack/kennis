"""A documentation site whose start page gave nothing says why.

Trial 7.1, 7.2 and 7.7 (2026-11-28, #721): `docs.pydantic.dev/2.12/` now
redirects to another host, and `example.invalid` does not resolve, and both
ended as "found nothing under '/'", exit 0 - the same words as an empty site.
The start page is the one request whose failure explains an empty crawl, so
the add is refused naming it, and a refused add exits 1 (#706).
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from kennis.engine.corpus.add import AddOptions, add_docs
from kennis.engine.corpus.collection import Collection
from kennis.engine.events import Outcome
from kennis.engine.refusals import SiteUnreached
from kennis.render.refusals import describe_refusal, remedies_for_refusal

START = "https://docs.example.org/2.12/"
MOVED = "https://example.org/docs/validation/2.12/"


@pytest.fixture
def docs(tmp_path: Path) -> Collection:
    return Collection(root=tmp_path / "corpus", name="docs")


def unresolved(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("[Errno -2] Name or service not known", request=request)


def moved_elsewhere(request: httpx.Request) -> httpx.Response:
    if request.url.host == "docs.example.org":
        target = MOVED + request.url.path.removeprefix("/2.12/")
        return httpx.Response(301, headers={"location": target})
    return httpx.Response(404)


def refusal_of(docs: Collection, handler: httpx.MockTransport) -> SiteUnreached:
    report = add_docs(
        docs,
        [START],
        AddOptions(project="example", version="2.12", request_delay_seconds=0),
        client=httpx.Client(transport=handler),
    )
    (outcome,) = report.outcomes
    assert outcome.outcome is Outcome.FAILED
    assert outcome.identifier == START
    assert isinstance(outcome.refusal, SiteUnreached), outcome.refusal
    return outcome.refusal


def test_a_host_that_cannot_be_reached_is_refused_saying_so(docs: Collection):
    refusal = refusal_of(docs, httpx.MockTransport(unresolved))

    said = describe_refusal(refusal)
    assert "could not be reached" in said
    assert "Name or service not known" in said
    assert "found nothing" not in said


def test_a_start_page_moved_to_another_site_names_where(docs: Collection):
    refusal = refusal_of(docs, httpx.MockTransport(moved_elsewhere))

    assert refusal.moved_to == MOVED
    assert MOVED in describe_refusal(refusal)
    assert remedies_for_refusal(refusal) == (f"kennis corpus add -d {MOVED}",)


def test_a_start_page_answering_an_error_says_its_status(docs: Collection):
    refusal = refusal_of(docs, httpx.MockTransport(lambda request: httpx.Response(503)))

    assert refusal.status == 503
    assert "503" in describe_refusal(refusal)
