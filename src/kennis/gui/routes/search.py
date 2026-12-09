"""Searching: the page, the results htmx swaps in, and the history of what
was asked.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Final
from urllib.parse import quote

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import (
    HTMLResponse,
    RedirectResponse,
)

from kennis.context import existing_corpus
from kennis.engine.context.groups import project_of_group
from kennis.engine.context.projects import present_bundles, project_named
from kennis.engine.corpus.collection import Collection
from kennis.engine.docs.versions import chosen_or_default, project_versions
from kennis.engine.errors import (
    KennisError,
)
from kennis.gui import history, words
from kennis.gui.configuration import setting_address
from kennis.gui.pages import (
    shown_groups_of,
    shown_key,
    shown_left_out,
    shown_model_notices,
    shown_orders,
    shown_recents,
    shown_skips,
    versions_query,
)
from kennis.gui.responses import SCOPES, TEMPLATES, action_page, from_htmx
from kennis.gui.tagged import chips_finder, tag_colours
from kennis.gui.theme import highlight_css, highlight_name
from kennis.retrieval import sweep
from kennis.scopes import EVERY_SCOPE

router = APIRouter()


def _prefetched(request: Request) -> bool:
    """Whether the browser fetched this on its own, ahead of the reader.

    A search is a GET, so a browser may fetch one before it is asked -
    a link to a recent search, hovered. That is not a search the reader
    made, and the history is a record of what the reader looked for.
    Chromium says `Sec-Purpose: prefetch`, Firefox `X-Moz: prefetch`, and
    older engines `Purpose: prefetch`.
    """
    headers = request.headers
    return any(
        "prefetch" in headers.get(name, "")
        for name in ("sec-purpose", "purpose", "x-moz")
    )


# How many more a "More from" link asks for, and the most one search
# may ask for per collection: enough to look further, not so many that a
# page of passages becomes a dump of the collection.
MORE_STEP: Final = 20
MOST: Final = 50


def _hits_context(
    question: str,
    scope: str,
    mode: str,
    order: str = "",
    *,
    k: int = 0,
    record: bool = True,
    versions: Sequence[str] = (),
    project: str = "",
    tags: Sequence[str] = (),
    owner: str = "",
) -> dict[str, object]:
    """What a search page and its partial both need.

    A failure becomes fields rather than an exception: a search box
    whose scope has no index should say so above the box the person is
    still typing in, not replace the page with an error.

    **Every scope by default**, through the same sweep the command
    line runs. Searching one collection at a time and defaulting to
    notes meant a reader looking for a paper from a cold start was
    answered nothing at all until they knew to change a dropdown.
    Concern #314 is what made one sweep possible.

    **Every project's context, or the one `project` names** (14g, #512):
    the window belongs to no project, so it is the same whichever one
    `kennis gui` was typed in.
    """
    context: dict[str, object] = {
        # What was asked. What the form offers - the scopes, the hint
        # for each, the modes - is a template global, because the form
        # is the bar's and is on every page.
        "question": question,
        "scope": scope,
        "mode": mode,
        # As the address names them, for the form's boxes to be ticked
        # by; `chosen` below is what the search and its links carry.
        "versions": tuple(versions),
        "project": project,
        # The tags the results are kept to (#625), as the address names
        # them: the box carries them on, and "Show everything" drops them.
        "kept_tags": tuple(tags),
        # Whose documents the search is kept to, `user` or `pack:<id>`;
        # empty is everyone's (boepie's issue, 2026-12-09).
        "owner": owner,
        "show_everything_href": f"/?q={quote(question)}&scope={quote(scope)}"
        + owner_query(owner)
        + (f"&project={quote(project)}" if project else ""),
        # Only this page's form searches as you type: live search swaps
        # into `#hits`, which no other page has.
        "searching_here": True,
        "groups": [],
        "more": {},
        "summary": None,
        "order": order,
        "skips": [],
        "keywords_only": None,
        "key": None,
        "orders": [],
        "order_label": words.ORDER_LABEL,
        "order_limit": words.ORDER_LIMIT,
        "nothing": words.NOTHING_FOUND,
        "problem": None,
        "resolution": None,
    }
    if not question:
        return context
    if scope not in SCOPES and scope != EVERY_SCOPE:
        context["problem"] = words.unknown_scope(scope, SCOPES)
        return context
    # Checked against what the window offers rather than by letting
    # `retrieval.as_mode` raise: its resolution is `kennis config get
    # retrieval.corpus_method`, which is the wrong remedy for someone
    # who edited an address. The same shape `preference_of` uses.
    if mode not in {value for value, _ in words.MODE_CHOICES}:
        context["problem"] = words.unknown_mode(mode)
        return context
    if order not in {value for value, _ in words.ORDER_CHOICES}:
        context["problem"] = words.unknown_order(order)
        return context
    # No scopes is the default search, which the setting decides (#669).
    asked = None if scope == EVERY_SCOPE else (scope,)
    # Three per collection unless "More from" asked for more: only ever
    # the first three showed, and narrowing to one collection still gave
    # three (the flows review, F4).
    wanted = k if 0 < k <= MOST else existing_corpus().settings.retrieval.default_top_k
    try:
        # A choice that searches what the default does is no choice, so
        # an ordinary search's address and history entry are unchanged.
        chosen = chosen_or_default(
            project_versions(
                Collection(root=existing_corpus().corpus_root, name="docs").path
            ),
            versions,
        )
        context["chosen_versions"] = chosen
        others = (project_named(project).bundle,) if project else present_bundles()
        found = sweep(
            question,
            scopes=asked,
            named=scope != EVERY_SCOPE,
            top_k=wanted,
            # Empty is "no mode given", which lets each scope use its
            # own setting. Not the same as "hybrid": a bundle index is
            # lexical by design.
            mode=mode or None,
            versions=chosen,
            bundle=None,
            others=others,
            tags=tags,
            owners=(owner,) if owner else (),
        )
        kept_colours = tag_colours(existing_corpus())
        # A passage a tag admitted is drawn in that tag's colour; with
        # several, the first named (#50).
        kept_colour = kept_colours.get(tags[0], "") if tags else ""
        context["groups"] = shown_groups_of(
            found,
            question,
            order,
            chips_finder(existing_corpus(), others),
            corpus_root=existing_corpus().corpus_root,
            paint=highlight_name("annotated-passage", kept_colour),
            scope=scope,
            mode=mode,
        )
        context["kept_tag_colours"] = kept_colours
        context["highlight_css"] = highlight_css([kept_colour])
        found_count = sum(len(hits) for hits in found.groups.values())
        # Any scope that filled its quota had more to give, so the
        # total is a floor. `default_top_k` is 3 per scope, which is
        # why this is the usual case rather than the exception.
        capped = any(len(hits) >= wanted for hits in found.groups.values())
        if wanted < MOST:
            asked_mode = f"&mode={quote(mode)}" if mode else ""
            context["more"] = {
                name: (
                    f"/?q={quote(question)}&{scope_query(name)}{asked_mode}"
                    f"{versions_query(chosen)}{tags_query(tags)}{owner_query(owner)}"
                    f"&k={min(wanted + MORE_STEP, MOST)}"
                )
                for name, hits in found.groups.items()
                if len(hits) >= wanted
            }
        if found_count:
            context["summary"] = words.results_for(
                found_count, capped=capped, question=question
            )
        key = shown_key(found)
        context["key"] = key
        # Only when both measures scored: with one, the results are
        # already in that measure's own order and a choice would change
        # nothing.
        if key is not None and len(key.lines) > 1:
            context["orders"] = shown_orders(
                question=question,
                scope=scope,
                mode=mode,
                order=order,
                versions=chosen,
            )
        context["skips"] = shown_skips(found)
        context["left_out"] = shown_left_out(found, question, mode)
        context["left_out_says"] = words.LEFT_OUT_BY_DEFAULT
        context["model_notices"] = shown_model_notices(found)
        # The command line has printed this since milestone 1 and the
        # page never did. A control offering "Meaning only" that
        # quietly returns lexical results is a control that lies, so
        # the mode selector is what made the omission matter.
        # Concern #381.
        #
        # One quiet notice for every collection it applies to, with the
        # step that would change it: three bold sentences, one per
        # collection, took the top of every page before a single result.
        if found.degraded:
            context["keywords_only"] = shown_keywords_only(found.degraded)
        # Here rather than in either route, because both run a search
        # and a reload, a Back and a keystroke must all record the
        # same way. A refused search is not recorded: it found
        # nothing because it could not run, which is not something to
        # offer the reader again.
        # Asking for more of a search already made is not a new one.
        if record and not k:
            history.record(
                question,
                scope=scope,
                mode=mode,
                hits=found_count,
                capped=capped,
                versions=chosen,
                project=project,
                tags=tuple(tags),
            )
    except KennisError as error:
        context["problem"] = str(error)
        context["resolution"] = error.resolution
    return context


def tags_query(tags: Sequence[str]) -> str:
    """`&tag=...` for each tag a search is kept to, so a link that runs it
    again keeps it (#625)."""
    return "".join(f"&tag={quote(tag)}" for tag in tags)


def owner_query(owner: str) -> str:
    """`&owner=...` when a search is kept to one owner, so a link that
    runs it again keeps it."""
    return f"&owner={quote(owner)}" if owner else ""


def scope_query(group: str) -> str:
    """The address's scope for more of one group: a project's notes are
    the context scope narrowed to its project."""
    project = project_of_group(group)
    if project is not None:
        return f"scope=context&project={quote(project)}"
    return f"scope={quote(group)}"


def shown_keywords_only(degraded: Sequence[str]) -> dict[str, str]:
    """The keywords-only notice, and what would give the search meaning.

    With no meaning model configured, building again changes nothing, so
    the way forward is Settings; with one, it is an index, opened in the
    dialog as the bar's Index opens it (`target`).
    """
    if existing_corpus().settings.embedding.backend == "none":
        label, href, target = (
            words.KEYWORDS_ONLY_CHOOSE,
            setting_address("embedding.backend"),
            "",
        )
    else:
        label, href, target = words.KEYWORDS_ONLY_INDEX, "/index", "#dialog"
    return {
        "sentence": words.keywords_only(degraded),
        "label": label,
        "href": href,
        "target": target,
    }


@router.get("/")
def serve_search(
    request: Request,
    q: str = "",
    scope: str = EVERY_SCOPE,
    mode: str = words.MODE_DEFAULT,
    order: str = "",
    k: int = 0,
    version: Annotated[list[str] | None, Query()] = None,
    project: str = "",
    tag: Annotated[list[str] | None, Query()] = None,
    owner: str = "",
) -> HTMLResponse:
    context = _hits_context(
        q,
        scope,
        mode,
        order,
        k=k,
        record=not _prefetched(request),
        versions=version or (),
        project=project,
        tags=tag or (),
        owner=owner,
    )
    _with_recents(context, q)
    return TEMPLATES.TemplateResponse(request, "search.html", context)


def _with_recents(context: dict[str, object], q: str) -> None:
    """The recent searches, only with no query: with one, the results have
    that space - a page showing both would put what was looked for before
    beside what was just found, which is two answers to one question. With
    none recorded, the first things to do (#740)."""
    context["recents"] = [] if q.strip() else shown_recents(history.recent())
    context["offer_start"] = not q.strip()
    context["recents_heading"] = words.RECENTS_HEADING
    context["recents_clear"] = words.RECENTS_CLEAR


@router.get("/history/clear")
def ask_to_clear_history(request: Request) -> HTMLResponse:
    """The question, asked before the reader's own words are removed. A GET
    that removes nothing, so a prefetcher following it costs nothing."""
    return action_page(
        request,
        "/history/clear",
        "forms/clear-history.html",
        {
            "clear_history_asked": words.CLEAR_HISTORY_ASKED,
            "clear_history_action": words.CLEAR_HISTORY_ACTION,
        },
    )


@router.post("/history/clear")
def clear_history(request: Request) -> Response:
    # A POST, because a GET that writes is one a prefetcher will
    # follow and this one destroys. The reader's own words are
    # in here and there has to be a way to remove them.
    history.clear()
    if not from_htmx(request):
        return RedirectResponse("/", status_code=303)
    context = _hits_context("", EVERY_SCOPE, words.MODE_DEFAULT)
    context["recents"] = []
    context["offer_start"] = True
    context["recents_heading"] = words.RECENTS_HEADING
    context["recents_clear"] = words.RECENTS_CLEAR
    return TEMPLATES.TemplateResponse(request, "recents.html", context)


@router.get("/hits")
def serve_hits(
    request: Request,
    q: str = "",
    scope: str = EVERY_SCOPE,
    mode: str = words.MODE_DEFAULT,
    order: str = "",
    k: int = 0,
    version: Annotated[list[str] | None, Query()] = None,
    project: str = "",
    tag: Annotated[list[str] | None, Query()] = None,
    owner: str = "",
) -> HTMLResponse:
    # The partial htmx swaps in. The same context as the page, so
    # a first load and a keystroke cannot disagree about what a
    # result looks like.
    context = _hits_context(
        q,
        scope,
        mode,
        order,
        k=k,
        record=not _prefetched(request),
        versions=version or (),
        project=project,
        tags=tag or (),
        owner=owner,
    )
    # The recents too, out of band: the page drawn for this address shows
    # them only with no query, and a typed search must leave the page its
    # reload would draw (#741).
    _with_recents(context, q)
    context["oob"] = True
    answer = TEMPLATES.TemplateResponse(request, "hits-answer.html", context)
    # **The address the reader should end up at, not the one that
    # was fetched.** `hx-push-url="true"` pushes the request URL,
    # which is this route - so Back and reload rendered the bare
    # fragment with no page around it. Found by walking the
    # interface, not by the suite. Concern #340.
    # The mode only when there was one, for the same reason a
    # recent search's link omits it: an address carrying `mode=`
    # says the reader chose the default rather than not having
    # chosen.
    chosen = f"&mode={quote(mode)}" if mode else ""
    carried = context.get("chosen_versions", ())
    pushed = versions_query(carried if isinstance(carried, tuple) else ())
    # The project too, or a reload forgets the filter it was chosen with.
    narrowed = f"&project={quote(project)}" if project else ""
    address = (
        f"/?q={quote(q)}&scope={quote(scope)}{narrowed}{chosen}{pushed}"
        f"{tags_query(tag or ())}{owner_query(owner)}"
    )
    # An empty box is not a search, so it takes no step of its own: a mode
    # or a scope chosen there, or the box emptied, replaces the entry the
    # page is on rather than adding one Back would visit (Brian, #741).
    answer.headers["HX-Push-Url" if q else "HX-Replace-Url"] = address
    return answer
