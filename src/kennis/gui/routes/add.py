"""The Add dialog: its tabs, the previews and checks it asks for as it is
filled in, the chooser for a path on this computer, and the add itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Final

from fastapi import APIRouter, Query, Request, Response
from fastapi.datastructures import FormData
from fastapi.responses import (
    HTMLResponse,
)

from kennis.context import Context, existing_corpus
from kennis.engine.corpus.add import AddOptions, AddReport, unusable_docs_input
from kennis.engine.corpus.collection import Collection
from kennis.engine.corpus.converters import Device
from kennis.engine.corpus.intake import uploaded_as
from kennis.engine.corpus.preview import check_lines, preview_paper, preview_site
from kennis.engine.corpus.schema import COLLECTION_NAMES
from kennis.engine.docs.versions import UNVERSIONED
from kennis.engine.errors import InputError
from kennis.engine.events import EventSink
from kennis.engine.history.outofband import OutOfBandChange
from kennis.engine.typed import without_quotes
from kennis.gui import words
from kennis.gui.adding import (
    FIRST_BLOCKS,
    FIXED_COLLECTIONS,
    add_fields,
    add_kind,
    add_tabs,
    chooser_target,
    destination_of,
    filled,
    listing_of,
    paper_prefill,
    preview_ways,
    shown_checks,
    shown_paper_found,
    shown_paper_preview,
    shown_site_preview,
)
from kennis.gui.pages import known_groups
from kennis.gui.responses import (
    TEMPLATES,
    action_page,
    from_htmx,
    refused_in_the_form,
)
from kennis.gui.routes.jobs import started
from kennis.gui.uploads import NamedAsSent, PostedWithFiles, Staged
from kennis.operations import (
    GroupBlock,
    add_documents,
    add_in_groups,
)

router = APIRouter()


def _lines(given: str) -> list[str]:
    """One identifier per line, blank lines ignored.

    A textarea rather than a single field because a batch is the
    ordinary case - a folder of papers arrives as a list - and because
    a space-separated field cannot hold a path with a space in it.
    """
    return [without_quotes(line) for line in given.splitlines() if line.strip()]


# The collections whose directories are groups a reader names.
_GROUPED = ("literature", "notes")


def _add_context(
    asked: str, given: Mapping[str, str] | None = None
) -> dict[str, object]:
    """One tab of the Add dialog, with any place it was opened on filled in."""
    kind = add_kind(asked)
    settings = existing_corpus().settings
    return {
        "kind": kind,
        "tabs": add_tabs(kind),
        "preamble": words.ADD_PREAMBLES[kind],
        "add_tip": words.ADD_TIPS[kind],
        "add_tab_label": dict(words.ADD_TABS)[kind],
        "fields": filled(
            add_fields(
                kind,
                default_group=settings.corpus.default_group,
                keep_original=settings.corpus.keep_original,
            ),
            given or {},
        ),
        "fixed_collection": FIXED_COLLECTIONS.get(kind),
        "collections": COLLECTION_NAMES,
        "first_blocks": FIRST_BLOCKS,
        "add_action": words.ADD_ACTIONS[kind],
        "adds_to": words.ADDS_TO,
        "cancel": words.CANCEL,
        "destination": destination_of(kind, given or {}),
        # Groups, not docs projects: a docs page's directory is its project.
        "known_groups": known_groups(existing_corpus(), _GROUPED),
    }


def _group_blocks(form: FormData, project: str | None) -> list[GroupBlock] | str:
    """The Several by group tab's blocks that have lines, or why not.

    A block with no lines is skipped - two are drawn whether or not both
    are wanted - and a block with lines and no name is refused, because
    the name is the point of the tab.
    """
    numbers = sorted(
        int(key.removeprefix("lines-"))
        for key in form
        if key.startswith("lines-") and key.removeprefix("lines-").isdigit()
    )
    blocks: list[GroupBlock] = []
    for number in numbers:
        identifiers = _lines(str(form.get(f"lines-{number}") or ""))
        if not identifiers:
            continue
        name = str(form.get(f"group-{number}") or "").strip()
        if not name:
            return words.GROUP_NEEDS_A_NAME
        destination = str(form.get(f"collection-{number}") or "")
        if not destination:
            return words.CHOOSE_A_COLLECTION
        if destination not in COLLECTION_NAMES:
            return words.unknown_collection(destination)
        refusal = _docs_refusal(destination, identifiers, project)
        if refusal is not None:
            return refusal
        blocks.append(
            GroupBlock(
                collection=destination, group=name, identifiers=tuple(identifiers)
            )
        )
    return blocks


def _count(form: FormData, name: str, default: int) -> int | str:
    """A whole-number field, its default when empty, or why not."""
    given = str(form.get(name) or "").strip()
    if not given:
        return default
    if not given.isdigit() or int(given) < 1:
        return words.not_a_count(words.FIELD_LABELS[name], given)
    return int(given)


_KEEP_ORIGINAL_ASKED: Final = frozenset({"paper", "file"})


def _add_options(context: Context, form: FormData) -> AddOptions | str:
    """The engine's options, from the form and the settings behind it,
    or the sentence refusing a field that cannot be one.

    The settings supply what the form does not ask: a default group, a
    conversion batch size and the politeness delay are configuration
    rather than per-add decisions, and putting them on the page would
    invite changing them per add.
    """
    defaults = AddOptions()
    max_pages = _count(form, "max_pages", defaults.max_pages)
    if isinstance(max_pages, str):
        return max_pages
    max_depth = _count(form, "max_depth", defaults.max_depth)
    if isinstance(max_depth, str):
        return max_depth
    # Which paper a PDF is: asked only on the way in that adds a PDF, and
    # ignored on the other, where it is out of sight.
    identifier = (
        (str(form.get("identifier") or "") or None) if _from_a_pdf(form) else None
    )
    # Asked on the Paper tab alone, either way in, as `--entry-type` is a
    # literature option (#728). Checked by `AddOptions` against biblatex's
    # types, and refused beside the form in the engine's words.
    entry_type = (
        str(form.get("entry_type") or "").strip() or None
        if form.get("kind") == "paper"
        else None
    )
    try:
        return _options_of(context, form, max_pages, max_depth, identifier, entry_type)
    except InputError as refused:
        return str(refused)


_DEVICES: Final[dict[str, Device]] = {"auto": "auto", "cpu": "cpu", "gpu": "gpu"}


def _options_of(
    context: Context,
    form: FormData,
    max_pages: int,
    max_depth: int,
    identifier: str | None,
    entry_type: str | None,
) -> AddOptions:
    return AddOptions(
        max_pages=max_pages,
        max_depth=max_depth,
        title=_typed(
            str(form.get("title") or ""), str(form.get("prefilled-title") or "")
        )
        or None,
        group=str(form.get("group") or "")
        or context.settings.corpus.default_group
        or None,
        # The Paper and Files tabs draw the box from the setting, so on
        # those an absent box was unticked; the others draw none and keep
        # the setting (#718).
        keep_original=(
            form.get("keep_original") == "on"
            if form.get("kind") in _KEEP_ORIGINAL_ASKED
            else context.settings.corpus.keep_original
        ),
        identifier=identifier,
        entry_type=entry_type,
        citekey=_typed(
            str(form.get("citekey") or ""), str(form.get("prefilled-citekey") or "")
        )
        or None,
        unpaywall_email=context.settings.literature.unpaywall_email,
        project=str(form.get("project") or "") or None,
        version=str(form.get("version") or "").strip() or None,
        refresh=form.get("refresh") == "on",
        # Posted only by the button that converts a document again on the
        # CPU (#696); anything else is the setting.
        device=_DEVICES.get(str(form.get("device") or "")),
        batch_size=context.settings.conversion.batch_size,
        # arXiv's pacing, for arXiv: a site gets the docs default.
        request_delay_seconds=(
            None
            if form.get("kind") == "site" or form.get("collection") == "docs"
            else context.settings.literature.request_delay
        ),
        extra_file_types=(),
    )


def _from_a_pdf(form: FormData) -> bool:
    """Whether the Paper tab's PDF way in is the one chosen."""
    return form.get("kind") == "paper" and form.get("source") == "pdf"


def _nothing_to_add(form: FormData) -> str:
    """What to give, said for the tab that was left empty."""
    if form.get("kind") != "paper":
        return words.NOTHING_TO_ADD
    return words.NO_PDF if _from_a_pdf(form) else words.NO_IDENTIFIER


@router.get("/add")
def serve_add_form(
    request: Request,
    kind: str = "",
    collection: str = "",
    group: str = "",
    project: str = "",
    source: str = "",
    pdf: str = "",
    identifier: str = "",
) -> HTMLResponse:
    # The place is filled in when the dialog is opened from the tree's
    # Add here; choosing the row was the reader choosing it (#431). The
    # way in and the paper are filled when it is opened as the way out of
    # a refusal: a paper kennis could not fetch, added from a PDF (#475).
    given = {
        "collection": collection,
        "group": group,
        "project": project,
        "source": source,
        "pdf": pdf,
        "identifier": identifier,
    }
    return action_page(request, "/add", "forms/add.html", _add_context(kind, given))


@router.get("/add/block")
def serve_add_block(request: Request, index: int = 1) -> HTMLResponse:
    """One more group, and the button that asks for the one after."""
    return TEMPLATES.TemplateResponse(
        request,
        "forms/add-blocks.html",
        {"index": max(1, min(index, 999)), "collections": COLLECTION_NAMES},
    )


# Plain `def`, not `async`: a preview may ask arXiv or probe a site,
# and a blocking request inside an `async` route would stall every
# other request until it answered. FastAPI runs these on a thread.
@router.get("/add/preview/paper")
def preview_a_paper(
    request: Request,
    identifiers: str = "",
    citekey: str = "",
    title: str = "",
    source: str = "",
    pdf: str = "",
    identifier: str = "",
    prefilled_title: str = Query("", alias="prefilled-title"),
    prefilled_citekey: str = Query("", alias="prefilled-citekey"),
) -> HTMLResponse:
    # From a PDF, the paper is the one its identifier names, when given:
    # looked up as it is typed, so the reader sees which paper it will be.
    if source == "pdf":
        papers_named = [identifier.strip()] if identifier.strip() else _lines(pdf)
    else:
        papers_named = _lines(identifiers)
    first = next(iter(papers_named), "")
    typed_title = _typed(title, prefilled_title)
    typed_citekey = _typed(citekey, prefilled_citekey)
    context = existing_corpus()
    papers = Collection(root=context.corpus_root, name="literature")
    preview = preview_paper(
        papers,
        first,
        citekey=typed_citekey or None,
        title=typed_title or None,
        unpaywall_email=context.settings.literature.unpaywall_email,
    )
    # The field whose input asked is the one the reader is in: emptied to
    # type afresh, it must not be refilled under the cursor.
    kept = {"title"} if typed_title else set()
    kept |= {"citekey"} if typed_citekey else set()
    kept |= {request.headers.get("HX-Trigger-Name", "")}
    redraws = paper_prefill(
        preview, several=len(papers_named) > 1, kept=frozenset(kept)
    )
    fields = {field.name: field for field in add_fields("paper", default_group=None)}
    in_fields = frozenset(name for name, value in redraws if value)
    return TEMPLATES.TemplateResponse(
        request,
        "forms/add-preview.html",
        {
            "found": shown_paper_found(preview, in_fields=in_fields),
            "lines": shown_paper_preview(preview, in_fields=in_fields),
            "ways": preview_ways(preview),
            "redraws": [(fields[name], value) for name, value in redraws],
        },
    )


def _typed(value: str, prefilled: str) -> str:
    """`value` when the reader typed it; empty when it is what kennis
    filled in, which is a suggestion rather than an answer."""
    value = value.strip()
    return "" if value == prefilled.strip() else value


@router.get("/add/preview/site")
def preview_a_site(
    request: Request,
    identifiers: str = "",
    project: str = "",
    version: str = "",
    probe: str = "",
    fill_version: str = Query("", alias="fill-version"),
) -> HTMLResponse:
    """What a docs add would file the pages under. `fill-version` is the
    Use unversioned button: the Version field is redrawn holding it, as the
    reader's own answer rather than a suggestion, since they chose it."""
    first = next(iter(_lines(identifiers)), "")
    probed = bool(probe) and bool(first)
    chosen = UNVERSIONED if fill_version == UNVERSIONED else version.strip()
    preview = preview_site(
        first,
        project=project.strip() or None,
        version=chosen or None,
        probe=probed,
    )
    filled = (
        [
            replace(field, value=UNVERSIONED)
            for field in add_fields("site", default_group=None)
            if field.name == "version"
        ]
        if fill_version == UNVERSIONED
        else []
    )
    return TEMPLATES.TemplateResponse(
        request,
        "forms/add-preview.html",
        {
            "lines": shown_site_preview(preview, probed=probed),
            "fill_version": (
                f"/add/preview/site?fill-version={UNVERSIONED}"
                if preview.version is None and first
                else None
            ),
            "use_unversioned": words.USE_UNVERSIONED,
            "filled": filled,
        },
    )


@router.get("/add/check")
def check_a_block(request: Request, index: int = 1) -> HTMLResponse:
    """Each line of one group, as its own tab would recognise it."""
    asked = request.query_params
    destination = asked.get(f"collection-{index}", "notes")
    if destination not in COLLECTION_NAMES:
        destination = "notes"
    target = Collection(root=existing_corpus().corpus_root, name=destination)
    checks = check_lines(target, _lines(asked.get(f"lines-{index}", "")))
    return TEMPLATES.TemplateResponse(
        request, "forms/add-check.html", {"checks": shown_checks(checks)}
    )


@router.get("/skip")
def serve_skip(request: Request) -> HTMLResponse:
    """What Skip beside a refusal's repairs amounts to: nothing.

    No engine change and nothing written - the item was already
    refused and the rest of the add went on. A GET, because it
    changes nothing, and a page without a script so the button is
    never dead.
    """
    if from_htmx(request):
        return TEMPLATES.TemplateResponse(request, "skipped.html", {})
    return TEMPLATES.TemplateResponse(request, "skipped-page.html", {})


@router.get("/browse")
def serve_chooser(
    request: Request, target: str = "", path: str = "", folders: str = ""
) -> HTMLResponse:
    """One folder of this computer, for a field to take a path from.

    Read-only and names only, under the same token as every route.
    Without a script it is a page of paths to copy, because nothing
    else can put one into a form.
    """
    chosen = chooser_target(target)
    if chosen is None:
        return HTMLResponse(words.NOT_A_FIELD, status_code=400)
    wants_folders = bool(folders)
    context = {
        "target": chosen,
        "folders": wants_folders,
        "listing": listing_of(path, target=chosen, folders=wants_folders),
    }
    if from_htmx(request):
        return TEMPLATES.TemplateResponse(request, "chooser.html", context)
    return TEMPLATES.TemplateResponse(
        request,
        "chooser-page.html",
        {**context, "page": True},
    )


def _docs_refusal(
    destination: str,
    identifiers: list[str],
    project: str | None,
    version: str | None = None,
) -> str | None:
    """Why a docs add of these lines cannot start, asked before it does."""
    if destination != "docs":
        return None
    unusable = unusable_docs_input(
        identifiers,
        project=project,
        version=version,
        docs_root=Collection(root=existing_corpus().corpus_root, name="docs").path,
    )
    return None if unusable is None else words.docs_input_refused(*unusable)


@router.post("/add")
def start_add(request: Request, posted: PostedWithFiles) -> Response:
    """Start an add and answer with somewhere to watch it.

    Answers at once rather than when the work is done: one PDF is
    twenty seconds of MinerU and a documentation crawl is minutes,
    and a POST that returns at the end is a browser that appears to
    have hung.
    """
    form = posted.fields
    context = existing_corpus()
    options = _add_options(context, form)
    if isinstance(options, str):
        return refused_in_the_form(request, "#add-problem", options)
    if form.get("kind") == "group":
        blocks = _group_blocks(form, options.project)
        if isinstance(blocks, str):
            return refused_in_the_form(request, "#add-problem", blocks)
        if not blocks:
            return refused_in_the_form(request, "#add-problem", words.NOTHING_TO_ADD)
        restored: list[OutOfBandChange] = []
        return started(
            request,
            "add",
            lambda events: add_in_groups(
                context, blocks, options, events=events, restored=restored
            ),
            restored=restored,
        )
    # What the browser's own picker sent, beside whatever was typed: the
    # one way to choose a file that works whichever computer kennis is on.
    # The Paper tab adds from the way in chosen and only that: a PDF left
    # in the picker of the way not chosen is out of sight, and is not
    # added behind the reader's back.
    if form.get("kind") == "paper" and not _from_a_pdf(form):
        posted.discard("upload")
        uploads = Staged()
        typed = "identifiers"
    else:
        uploads = posted.staged("upload")
        typed = "pdf" if form.get("kind") == "paper" else "identifiers"
    identifiers = _lines(str(form.get(typed) or "")) + [
        str(path) for path in uploads.paths
    ]
    destination = str(form.get("collection") or "")
    if not identifiers:
        return refused_in_the_form(request, "#add-problem", _nothing_to_add(form))
    if not destination:
        return refused_in_the_form(request, "#add-problem", words.CHOOSE_A_COLLECTION)
    if destination not in COLLECTION_NAMES:
        return refused_in_the_form(
            request, "#add-problem", words.unknown_collection(destination)
        )
    refusal = _docs_refusal(destination, identifiers, options.project, options.version)
    if refusal is not None:
        return refused_in_the_form(request, "#add-problem", refusal)
    put_back: list[OutOfBandChange] = []

    def add(events: EventSink) -> AddReport:
        with uploaded_as(uploads.names):
            return add_documents(
                context,
                destination,
                identifiers,
                options,
                events=NamedAsSent(events, uploads.names),
                restored=put_back,
            )

    return started(request, "add", add, restored=put_back)
