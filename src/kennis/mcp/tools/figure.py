"""The `figure` tool: an image a document links, as an image (#642).

`read` answers a passage's text, in which a figure is a link and a
caption. This answers the image. **A tool of its own, and never part of
`read`** (Brian, 2026-11-12): an image is paid for in an agent's context
by its size, so reading text must not bring one unless it was asked for.

What may be asked for, what is fetched and from where are `kennis/figures.py`'s
rules, which the service applies: only an image the document's own
markdown links, kept beside it or held at a site the user named.

**A site the user has not named is asked about** (Brian, 2026-12-03,
#746): the question goes to the agent's client, which shows it to the
person (MCP elicitation); the agent cannot answer it. Fetch this time,
always trust the site (saved as `config set` saves it), or do not fetch.
A client that cannot be asked is told where the setting is.

**Batched, as `read` is.** One figure that fails is a line saying why, and
the others are still answered.
"""

from __future__ import annotations

import base64
from collections.abc import Awaitable, Callable
from enum import StrEnum
from functools import partial
from typing import Final
from urllib.parse import urlparse

import anyio
from fastmcp import Context
from fastmcp.exceptions import ToolError
from fastmcp.server.elicitation import (
    AcceptedElicitation,
    handle_elicit_accept,
    parse_elicit_response_type,
)
from fastmcp.utilities.types import Image
from mcp.shared.exceptions import MCPError
from mcp.types import (
    ClientCapabilities,
    ElicitationCapability,
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    InputRequiredResult,
)
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from kennis.client import api
from kennis.context import existing_corpus
from kennis.engine.errors import FigureHostNotTrusted, KennisError
from kennis.render.words import DOCS_SITE

# How many figures one call answers. Each is an image in the agent's
# context, so fewer than `read`'s passages.
_MAX_FIGURES: Final = 4

_NOTHING: Final = "no figures named"

_SETTING: Final = "figures.trusted_hosts"
FIGURES_FROM_SITES: Final = f"{DOCS_SITE}how-to/serve-an-agent/#figures-from-sites"


class Decision(StrEnum):
    """The user's answer to "fetch this figure from <host>?"."""

    ONCE = "once"
    ALWAYS = "always"
    NO = "no"
    # The client cannot ask: no elicitation, or it failed to answer.
    UNASKABLE = "unaskable"


# Asks the user about a host, given the first address from it in the call.
type Ask = Callable[[str, str], Awaitable[Decision]]


async def figure(
    document_id: str, names: list[str], ctx: Context
) -> list[str | Image] | InputRequiredResult:
    """Look at figures of a document in `notes`, `literature` or `docs`.

    `read` shows a figure as a link and its caption, such as
    `![](3f9a1c0b7d2e4a68.jpg)` followed by `Figure 2. ...`. Pass the
    document's `document_id` and, in `names`, the text between the
    parentheses of each figure you want, copied exactly: a file name, or a
    full `https://` address. At most 4 a call.

    Call this only when seeing the figure matters to the answer - a plot
    whose values the text does not give, a diagram a caption refers to. An
    image costs far more to read than the passage around it.

    A figure kept with the document is answered at once. One held at a web
    site the user has not trusted is fetched only after the user agrees:
    kennis asks them through your client, and the answer is theirs, not
    yours. A fetch may take some seconds. A document converted before
    images were kept has links and no images.

    Each figure is answered as a line naming it and then the image; one
    that cannot be had is a line saying why, and does not cost the others.
    """
    if not _can_ask(ctx):
        return await answered_figures(document_id, names, _unaskable)
    if not _is_modern(ctx):

        async def ask(host: str, address: str) -> Decision:
            return await _asked_now(ctx, host, address)

        return await answered_figures(document_id, names, ask)
    # The 2026-07-28 protocol has no question from the server mid-call: the
    # tool returns the questions, the client asks the person and calls again
    # with the answers, and the tool runs again from the top (SEP-2322).
    answers = _answers_of(ctx)
    waiting: dict[str, str] = {}

    async def answered(host: str, address: str) -> Decision:
        if host in answers:
            return answers[host]
        waiting.setdefault(host, address)
        return Decision.NO

    figures = await answered_figures(document_id, names, answered)
    if waiting:
        return InputRequiredResult(
            result_type="input_required",
            input_requests={
                host: ElicitRequest(
                    method="elicitation/create",
                    params=ElicitRequestFormParams(
                        message=_question(host, address),
                        requested_schema=_QUESTION.schema,
                    ),
                )
                for host, address in waiting.items()
            },
        )
    return figures


async def answered_figures(
    document_id: str, names: list[str], ask: Ask
) -> list[str | Image]:
    """The tool's answer, with the asking passed in so a test can answer."""
    if not names:
        return [_NOTHING]
    if len(names) > _MAX_FIGURES:
        return [
            f"{len(names)} figures is more than one call answers. "
            f"Ask for at most {_MAX_FIGURES}."
        ]
    corpus_root = existing_corpus().corpus_root
    # One question per host per call: three figures from one site are one
    # decision.
    decided: dict[str, Decision] = {}
    answered: list[str | Image] = []
    for name in names:
        also_trusting: str | None = None
        while True:
            try:
                found = await anyio.to_thread.run_sync(
                    partial(
                        api.figure,
                        corpus_root,
                        document_id,
                        name,
                        also_trusting=also_trusting,
                    )
                )
            except FigureHostNotTrusted as error:
                host = (urlparse(name).hostname or "").lower()
                if also_trusting is not None or not host:
                    answered.append(_refused(name, error))
                    break
                if host not in decided:
                    decided[host] = await ask(host, name)
                    if decided[host] is Decision.ALWAYS:
                        await anyio.to_thread.run_sync(_trust_always, host)
                decision = decided[host]
                if decision in (Decision.ONCE, Decision.ALWAYS):
                    also_trusting = host
                    continue
                answered.append(_not_asked(name, host, decision))
                break
            except KennisError as error:
                answered.append(_refused(name, error))
                break
            answered.append(f"{name}  ({found.origin}, {found.media_type})")
            answered.append(
                Image(
                    data=base64.b64decode(found.data),
                    format=found.media_type.removeprefix("image/"),
                )
            )
            break
    return answered


def _question(host: str, address: str) -> str:
    return (
        f"An agent asks kennis for a figure held at {host}: {address}. "
        f"Fetching it tells {host} which document is being read. Fetch it?"
    )


# The three answers, as fastmcp builds a titled single choice.
_QUESTION: Final = parse_elicit_response_type(
    {
        Decision.ONCE.value: {"title": "Fetch it this time"},
        Decision.ALWAYS.value: {"title": "Always fetch figures from this site"},
        Decision.NO.value: {"title": "Do not fetch"},
    },
    response_title="Fetch the figure?",
)


def _can_ask(ctx: Context) -> bool:
    wanted = ClientCapabilities(elicitation=ElicitationCapability())
    return ctx.session.check_client_capability(wanted)


def _is_modern(ctx: Context) -> bool:
    request = ctx.request_context
    return request is not None and request.protocol_version in MODERN_PROTOCOL_VERSIONS


async def _unaskable(host: str, address: str) -> Decision:
    return Decision.UNASKABLE


async def _asked_now(ctx: Context, host: str, address: str) -> Decision:
    """The user's answer, asked during the call (the handshake-era
    protocol); UNASKABLE when the client fails to answer."""
    try:
        answer = await ctx.elicit(
            _question(host, address),
            {
                Decision.ONCE.value: {"title": "Fetch it this time"},
                Decision.ALWAYS.value: {"title": "Always fetch figures from this site"},
                Decision.NO.value: {"title": "Do not fetch"},
            },
            response_title="Fetch the figure?",
        )
    except (ToolError, MCPError):
        return Decision.UNASKABLE
    if not isinstance(answer, AcceptedElicitation):
        return Decision.NO
    return _decision_of(answer.data)


def _answers_of(ctx: Context) -> dict[str, Decision]:
    """The answers a client sent back for the questions of the last round,
    by host. A question the person declined or cancelled is NO; one the
    client could not show (an error in its place) is UNASKABLE."""
    responses = ctx.input_responses or {}
    answers: dict[str, Decision] = {}
    for host, response in responses.items():
        if not isinstance(response, ElicitResult):
            answers[host] = Decision.UNASKABLE
        elif response.action != "accept":
            answers[host] = Decision.NO
        else:
            try:
                accepted = handle_elicit_accept(_QUESTION, response.content)
            except ValueError:
                answers[host] = Decision.NO
                continue
            answers[host] = _decision_of(accepted.data)
    return answers


def _decision_of(value: object) -> Decision:
    try:
        decision = Decision(str(value))
    except ValueError:
        return Decision.NO
    return decision if decision is not Decision.UNASKABLE else Decision.NO


def _trust_always(host: str) -> None:
    """Add `host` to the setting, keeping the hosts already there, the way
    `kennis config set` writes it."""
    from kennis.engine.setup import apply_answers

    hosts = _hosts_in_force() | {host}
    apply_answers({_SETTING: " ".join(sorted(hosts))}, clearing=True)


def _refused(name: str, error: KennisError) -> str:
    resolution = f" Run `{error.resolution}`." if error.resolution else ""
    return f"{name}: {error}.{resolution}"


def _not_asked(name: str, host: str, decision: Decision) -> str:
    """Why a figure from an untrusted host was not fetched."""
    if decision is Decision.NO:
        return (
            f"{name}: not fetched: the user declined to fetch figures from "
            f"{host}. Do not ask again in this conversation unless they say so."
        )
    hosts = " ".join(sorted(_hosts_in_force() | {host}))
    return (
        f"{name}: not fetched: kennis could not ask the user, because this "
        f"client cannot show kennis's question. Fetching a figure tells {host} "
        "which document is being read, so it is fetched only from a site the "
        "user trusts. The user can trust it in the kennis window (Settings, "
        f"the Documents tab, under Reading), or by running `kennis config set "
        f'{_SETTING} "{hosts}"`. See {FIGURES_FROM_SITES}'
    )


def _hosts_in_force() -> frozenset[str]:
    from kennis.engine.settings import figure_hosts, load_settings

    return figure_hosts(load_settings().figures.trusted_hosts)


__all__ = ["Decision", "answered_figures", "figure"]
