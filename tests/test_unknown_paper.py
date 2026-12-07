"""A paper arXiv has no record of is refused as one.

Trial 12.6 (2026-11-28, #723): a well-formed arXiv identifier with no paper
behind it was reported as arXiv not answering and as having no rendering.
arXiv's abs page answers 404 for an identifier it does not know.
"""

from __future__ import annotations

from pathlib import Path

import httpx

from kennis.engine.corpus.add import AddOptions
from kennis.engine.corpus.collection import Collection
from kennis.engine.events import Outcome
from kennis.render.refusals import describe_refusal


def test_a_paper_arxiv_has_no_record_of_is_refused_as_unknown(tmp_path: Path):
    """Trial 12.6 (#723): the add asked for its text after the lookup found
    nothing, and the two failures said arXiv "did not answer" and had "no
    rendering". One refusal, asked of no rendering: the paper is not there.
    """
    from kennis.engine.corpus.add import add_literature
    from kennis.engine.refusals import UnknownPaper

    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        asked.append(f"{request.url.host}{request.url.path}")
        if request.url.host == "arxiv.org" and request.url.path.startswith("/abs/"):
            return httpx.Response(404)
        return httpx.Response(503)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    report = add_literature(
        Collection(root=tmp_path / "corpus", name="literature"),
        ["2511.99999"],
        AddOptions(request_delay_seconds=0),
        arxiv=client,
        client=client,
    )

    (outcome,) = report.outcomes
    assert outcome.outcome is Outcome.FAILED
    assert outcome.refusal == UnknownPaper(named="2511.99999", arxiv_id="2511.99999")
    assert describe_refusal(outcome.refusal) == (
        "arXiv has no paper '2511.99999'; check the identifier"
    )
    assert not [one for one in asked if "/html/" in one or "/pdf/" in one], asked
