"""The agent's `figure` asks the user before fetching from a site they have
not trusted (Brian, 2026-12-03; sketch `2026-12-06-ask-before-fetching-a-figure`).

MCP elicitation sends a question to the agent's client, which shows it to
the person. Three answers: fetch this time, always trust the site (saved in
`figures.trusted_hosts` as `config set` saves it), or do not fetch. A
client that cannot be asked is told where the setting is. No test reaches
a host: `asked` answers every fetch here.
"""

# ruff: noqa: F811 - the fixtures are imported from test_figures_for_agents

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from click.testing import CliRunner
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult
from fastmcp.client.transports import ClientTransport
from fastmcp.utilities.types import Image

from kennis.cli.__main__ import main
from kennis.context import Context
from kennis.engine.corpus.document import Document
from kennis.engine.errors import FigureHostNotTrusted, InputError
from kennis.engine.settings import load_settings
from kennis.figures import figure_of
from kennis.mcp.server import build_server
from kennis.mcp.tools.figure import Decision, answered_figures
from kennis.render.html import ARXIV_MISSING_FIGURES_ISSUE
from test_figures_for_agents import (  # noqa: F401 - fixtures
    ARXIV,
    ELSEWHERE,
    KEPT,
    LACKING,
    PLAIN,
    asked,
    context,
    fetched_images,
    paper,
)

type Asked = list[tuple[str, str]]


def answering_with(
    decision: Decision, questions: Asked
) -> Callable[[str, str], Awaitable[Decision]]:
    async def ask(host: str, address: str) -> Decision:
        questions.append((host, address))
        return decision

    return ask


def run(
    paper: Document, names: list[str], decision: Decision, questions: Asked
) -> list[str | Image]:
    return asyncio.run(
        answered_figures(paper.id, names, answering_with(decision, questions))
    )


def trusted_hosts() -> str:
    return load_settings().figures.trusted_hosts


# ---------------------------------------------------------------------------
# The engine: a host trusted for one call
# ---------------------------------------------------------------------------


def test_an_untrusted_host_is_its_own_refusal(
    context: Context, paper: Document, asked: list[str]
) -> None:
    """The MCP process tells "ask the user" from any other refusal by the
    class, which crosses the service's wire by name."""
    with pytest.raises(FigureHostNotTrusted):
        figure_of(context, paper.id, ARXIV)


def test_plain_http_is_not_a_host_to_ask_about(
    context: Context, paper: Document, asked: list[str]
) -> None:
    with pytest.raises(InputError) as refused:
        figure_of(context, paper.id, PLAIN)
    assert not isinstance(refused.value, FigureHostNotTrusted)


def test_a_host_trusted_for_one_call_is_fetched_from(
    context: Context, paper: Document, asked: list[str]
) -> None:
    found = figure_of(context, paper.id, ARXIV, also_trusting="arxiv.org")

    assert found.origin == "fetched"
    assert fetched_images(asked) == [ARXIV]
    assert trusted_hosts() == ""


def test_trusting_one_host_does_not_admit_another(
    context: Context, paper: Document, asked: list[str]
) -> None:
    with pytest.raises(FigureHostNotTrusted):
        figure_of(context, paper.id, ARXIV, also_trusting="example.org")
    assert asked == []


def test_a_figure_arxiv_lacks_links_to_the_known_issue(
    context: Context, paper: Document, asked: list[str]
) -> None:
    with pytest.raises(InputError) as refused:
        figure_of(context, paper.id, LACKING, also_trusting="arxiv.org")
    assert ARXIV_MISSING_FIGURES_ISSUE in str(refused.value)
    assert asked == []


# ---------------------------------------------------------------------------
# The tool: each answer
# ---------------------------------------------------------------------------


def test_fetch_this_time_fetches_and_saves_nothing(
    context: Context, paper: Document, asked: list[str]
) -> None:
    questions: Asked = []

    answered = run(paper, [ARXIV], Decision.ONCE, questions)

    assert questions == [("arxiv.org", ARXIV)]
    assert isinstance(answered[1], Image)
    assert fetched_images(asked) == [ARXIV]
    assert trusted_hosts() == ""


def test_a_host_is_asked_about_once_a_call(
    context: Context, paper: Document, asked: list[str]
) -> None:
    questions: Asked = []

    answered = run(paper, [ARXIV, KEPT, ARXIV], Decision.ONCE, questions)

    assert [host for host, _ in questions] == ["arxiv.org"]
    assert [type(part) for part in answered] == [str, Image, str, Image, str, Image]


def test_each_host_is_asked_about_on_its_own(
    context: Context, paper: Document, asked: list[str]
) -> None:
    questions: Asked = []

    run(paper, [ARXIV, ELSEWHERE], Decision.ONCE, questions)

    assert [host for host, _ in questions] == ["arxiv.org", "example.org"]


def test_fetch_this_time_is_asked_again_by_the_next_call(
    context: Context, paper: Document, asked: list[str]
) -> None:
    questions: Asked = []

    run(paper, [ARXIV], Decision.ONCE, questions)
    run(paper, [ARXIV], Decision.ONCE, questions)

    assert len(questions) == 2


def test_always_saves_the_host_and_is_not_asked_again(
    context: Context, paper: Document, asked: list[str]
) -> None:
    questions: Asked = []

    first = run(paper, [ARXIV], Decision.ALWAYS, questions)
    second = run(paper, [ARXIV], Decision.NO, questions)

    assert trusted_hosts() == "arxiv.org"
    assert len(questions) == 1
    assert isinstance(first[1], Image) and isinstance(second[1], Image)


def test_always_keeps_the_hosts_already_trusted(
    context: Context, paper: Document, asked: list[str]
) -> None:
    assert (
        CliRunner()
        .invoke(main, ["config", "set", "figures.trusted_hosts", "example.org"])
        .exit_code
        == 0
    )

    run(paper, [ARXIV], Decision.ALWAYS, [])

    assert trusted_hosts() == "arxiv.org example.org"


def test_do_not_fetch_refuses_and_fetches_nothing(
    context: Context, paper: Document, asked: list[str]
) -> None:
    (line,) = run(paper, [ARXIV], Decision.NO, [])

    assert isinstance(line, str)
    assert "declined" in line
    assert asked == []
    assert trusted_hosts() == ""


def test_a_client_that_cannot_be_asked_is_told_where_the_setting_is(
    context: Context, paper: Document, asked: list[str]
) -> None:
    (line,) = run(paper, [ARXIV], Decision.UNASKABLE, [])

    assert isinstance(line, str)
    assert asked == []
    assert "could not ask" in line
    assert "Settings" in line and "Documents" in line
    assert 'kennis config set figures.trusted_hosts "arxiv.org"' in line
    assert "serve-an-agent/#figures-from-sites" in line


def test_nothing_is_asked_about_a_figure_that_cannot_be_fetched(
    context: Context, paper: Document, asked: list[str]
) -> None:
    """arXiv's page for a figure it lacks, and plain HTTP, are refused
    whatever the user would answer, so asking would mislead."""
    questions: Asked = []

    answered = run(paper, [LACKING, PLAIN], Decision.ALWAYS, questions)

    assert questions == []
    assert ARXIV_MISSING_FIGURES_ISSUE in str(answered[0])
    assert trusted_hosts() == ""


# ---------------------------------------------------------------------------
# Over the protocol
# ---------------------------------------------------------------------------


def called(paper: Document, client: Client[ClientTransport]) -> list[object]:
    async def calling() -> list[object]:
        async with client:
            result = await client.call_tool(
                "figure", {"document_id": paper.id, "names": [ARXIV]}
            )
            return list(result.content)

    return asyncio.run(calling())


# "auto" negotiates 2026-07-28, where the tool returns its questions and is
# called again; "legacy" is the handshake-era protocol, where it asks
# during the call. Clients of both are in use.
PROTOCOLS = pytest.mark.parametrize("mode", ["auto", "legacy"])


@PROTOCOLS
def test_the_user_is_asked_through_the_agent_s_client(
    context: Context, paper: Document, asked: list[str], mode: str
) -> None:
    questions: list[str] = []

    async def handler(
        message: str, response_type: object, params: object, request: object
    ) -> str:
        questions.append(message)
        return "always"

    _, image = called(
        paper, Client(build_server(), elicitation_handler=handler, mode=mode)
    )

    assert len(questions) == 1 and "arxiv.org" in questions[0]
    assert getattr(image, "type", None) == "image"
    assert trusted_hosts() == "arxiv.org"


@PROTOCOLS
def test_a_client_without_asking_is_refused_with_the_setting(
    context: Context, paper: Document, asked: list[str], mode: str
) -> None:
    (text,) = called(paper, Client(build_server(), mode=mode))

    assert "could not ask" in str(getattr(text, "text", ""))
    assert asked == []


def test_a_client_that_fails_to_answer_is_treated_as_one_that_cannot(
    context: Context, paper: Document, asked: list[str]
) -> None:
    """Handshake-era only: on 2026-07-28 a client whose form fails never
    calls again, so the server has nothing to answer."""

    async def handler(
        message: str, response_type: object, params: object, request: object
    ) -> str:
        raise RuntimeError("the client's form broke")

    (text,) = called(
        paper, Client(build_server(), elicitation_handler=handler, mode="legacy")
    )

    assert "could not ask" in str(getattr(text, "text", ""))
    assert asked == []


@PROTOCOLS
def test_a_declined_question_fetches_nothing(
    context: Context, paper: Document, asked: list[str], mode: str
) -> None:
    async def handler(
        message: str, response_type: object, params: object, request: object
    ) -> ElicitResult[str]:
        return ElicitResult(action="decline")

    (text,) = called(
        paper, Client(build_server(), elicitation_handler=handler, mode=mode)
    )

    assert "declined" in str(getattr(text, "text", ""))
    assert asked == []
    assert trusted_hosts() == ""


def test_the_setting_file_is_where_always_wrote(
    context: Context, paper: Document, asked: list[str], tmp_path: Path
) -> None:
    run(paper, [ARXIV], Decision.ALWAYS, [])

    written = (tmp_path / "config" / "config.toml").read_text(encoding="utf-8")
    assert 'trusted_hosts = "arxiv.org"' in written
