"""Tags in the window (#625): every tag, one tag's page, the dialog that
tags a passage or a document, and removing a tag.

A target is named by its `kennis://` link in every form, as the hit card and
the inspector carry it. Tagging writes one small file and answers at once,
as Forget does; `tagging.change_tags` holds its own lock, so a tag written
here cannot interleave with one from the command line or an agent.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from kennis.citing import CiteRequest, request_for
from kennis.context import existing_corpus
from kennis.engine.errors import KennisError
from kennis.engine.tags import (
    TAG_COLOURS,
    colour_of,
    is_hex_colour,
    tag_name,
)
from kennis.gui import words
from kennis.gui.outcomes import ShownOutcome
from kennis.gui.pages import DOCUMENT_TAGS, tags_anchor
from kennis.gui.picking import colour_new_tags, names_posted
from kennis.gui.responses import (
    TEMPLATES,
    PostedForm,
    action_page,
    current_page,
    from_htmx,
    problem_page,
    refused_a_post,
    refused_in_the_form,
)
from kennis.gui.tagged import (
    chosen_colours_here,
    listings,
    pane_tags,
    present_bundles,
    shown_tagged,
    tag_href,
)
from kennis.gui.theme import TAG_COLOURS as TAG_COLOUR_VALUES
from kennis.links import target_of
from kennis.tagging import Tagged, annotation_on, change_tags

router = APIRouter()

# The colour form's choice that sends its picker's value instead (#629).
_OWN_COLOUR = "own"

# Where a refusal in the tag dialog is answered, above its still-filled field.
_OUTCOME = "#tag-outcome"


@router.get("/tags")
def serve_tags(request: Request, tag: str = "") -> HTMLResponse:
    """Every tag with its count, or, with `tag`, what that tag holds."""
    context = existing_corpus()
    if not tag:
        return TEMPLATES.TemplateResponse(
            request,
            "tags.html",
            {"tags": pane_tags(context), "tag": None, "tagged": []},
        )
    try:
        name = tag_name(tag)
        listing = next((one for one in listings(context) if one.name == name), None)
        if listing is None:
            raise KennisError(f"nothing is tagged {name}", resolution="kennis tags")
    except KennisError as error:
        return problem_page(request, error)
    chosen = chosen_colours_here(context)
    return TEMPLATES.TemplateResponse(
        request,
        "tags.html",
        {
            "tags": (),
            "tag": name,
            "tagged": shown_tagged(listing),
            "search_href": f"/?tag={name}",
            "back": tag_href(name),
            "colour": colour_of(name, chosen),
            "chosen_colour": chosen.get(name, "auto"),
            "chosen_hex": chosen[name] if is_hex_colour(chosen.get(name, "")) else "",
            "derived_hex": TAG_COLOUR_VALUES[colour_of(name, {})]["light"].lower(),
            "colour_own": words.TAG_COLOUR_OWN,
            "colour_choices": _colour_choices(),
            "colour_label": words.TAG_COLOUR_LABEL,
            "colour_set": words.TAG_COLOUR_SET,
            "derived_colour": colour_of(name, {}),
        },
    )


@router.get("/tags/add")
def ask_for_tags(request: Request, link: str = "") -> HTMLResponse:
    """The dialog that tags the passage or document `link` names, with the
    tags in use to tick and the comment it already has (#739 E)."""
    context = existing_corpus()
    try:
        title = _title_of(link)
        annotation = annotation_on(context, request_for(target_of(link)))
    except KennisError as error:
        return problem_page(request, error)
    return action_page(
        request,
        "/tags/add",
        "forms/tag.html",
        {
            "link": link,
            "tagging": words.tagging(title),
            "in_use": pane_tags(context),
            "comment": "" if annotation is None else annotation.comment or "",
            "outcome": None,
        },
    )


@router.get("/tags/check")
def check_tag_names(request: Request, names: str = "", tags: str = "") -> HTMLResponse:
    """What the names typed in a tag field would do (#739 E): each refused
    by the engine's own rule with its reason, and the ones no tag carries
    yet, offered a colour. `names` is the tag dialog's field and `tags`
    the annotation dialogs'; the field sends its own value alone."""
    in_use = {tag.name for tag in pane_tags(existing_corpus())}
    refused: list[str] = []
    new_names: list[str] = []
    for part in (names or tags).split(","):
        if not part.strip():
            continue
        try:
            name = tag_name(part.strip())
        except KennisError as error:
            refused.append(str(error))
            continue
        if name not in in_use and name not in new_names:
            new_names.append(name)
    return TEMPLATES.TemplateResponse(
        request,
        "tag-check.html",
        {
            "refused": refused,
            "new_names": new_names,
            "derived": {name: colour_of(name, {}) for name in new_names},
            "colours": _colour_choices(),
        },
    )


@router.post("/tags/add")
def add_tags(request: Request, form: PostedForm) -> Response:
    """Tag the passage with what was ticked and typed, give it the
    comment box's text, and colour any tag that was new (#739 E)."""
    link = str(form.get("link") or "")
    context = existing_corpus()
    try:
        names = names_posted(form, "names")
        before = {tag.name for tag in pane_tags(context)}
        comment = form.get("comment")
        tagged = change_tags(
            context,
            [request_for(target_of(link))],
            names,
            remove=False,
            comment=None if comment is None else str(comment),
        )
        if not tagged.refused:
            colour_new_tags(form, [name for name in names if name not in before])
    except KennisError as error:
        return _refused(request, str(error), error.resolution)
    if tagged.refused:
        refusal = tagged.refused[0]
        return _refused(request, refusal.message, refusal.resolution)
    if not from_htmx(request):
        return RedirectResponse(tag_href(names[0]), status_code=303)
    (change,) = tagged.changes
    return TEMPLATES.TemplateResponse(
        request,
        "outcome.html",
        {
            "outcome": _outcome(tagged, None if comment is None else str(comment)),
            "state": "",
            "redraws": _redraws(request, link)
            if change.changed or change.commented
            else [],
        },
    )


def _colour_choices() -> tuple[tuple[str, str], ...]:
    return (
        ("auto", words.TAG_COLOUR_AUTOMATIC),
        *((one, words.TAG_COLOUR_NAMES[one]) for one in TAG_COLOURS),
    )


def _redraws(request: Request, link: str) -> list[tuple[str, str, str]]:
    """What a tag just added changed on the page the dialog was opened on
    (#49): a result card's tags, or a document page's tag section. Each is
    asked for again from that page and taken out of it by its id; the page
    asks only for the ones it has.

    The page is htmx's `HX-Current-URL`, kept to its path and query, and
    nothing when it is not a path in this window.
    """
    page = current_page(request)
    if page is None:
        return []
    return [
        (element, page, f"#{element}") for element in (tags_anchor(link), DOCUMENT_TAGS)
    ]


@router.post("/tags/remove")
def remove_tag(request: Request, form: PostedForm) -> Response:
    """Take one tag from one annotation, then back to the page it was
    taken on.

    By the annotation's id when the page names one, which needs no index
    and no chunk, so a detached selection is removed as the page lists it;
    otherwise by the link."""
    link = str(form.get("link") or "")
    back = str(form.get("back") or "")
    annotation = str(form.get("annotation") or "")
    try:
        name = tag_name(str(form.get("tag") or ""))
        asked = (
            CiteRequest(
                annotation,
                annotation=True,
                bundle=_bundle_named(str(form.get("project") or "")),
            )
            if annotation
            else request_for(target_of(link))
        )
        change_tags(existing_corpus(), [asked], [name], remove=True)
    except KennisError as error:
        return refused_a_post(request, str(error), resolution=error.resolution)
    # Only a path in this window: a `back` naming another host is refused
    # in favour of the tag's own page.
    if not back.startswith("/") or back.startswith("//"):
        back = tag_href(name)
    return RedirectResponse(back, status_code=303)


def _bundle_named(project: str) -> Path | None:
    """The bundle of the listed project named `project`; None for none."""
    from kennis.engine.context.projects import known_projects

    if not project:
        return None
    for known in known_projects():
        if known.name == project:
            return known.bundle
    raise KennisError(
        f"no project on this machine is called '{project}'",
        resolution="kennis context list",
    )


@router.post("/tags/colour")
def colour_tag(request: Request, form: PostedForm) -> Response:
    """Choose a tag's colour, or go back to the one from its name (#627),
    in the corpus and every project that holds it; then its page again."""
    from kennis.tagging import colour_tags

    colour = str(form.get("colour") or "")
    picked = str(form.get("hex") or "")
    if colour == _OWN_COLOUR or (picked and picked != form.get("drawn-hex")):
        colour = picked
    try:
        name = tag_name(str(form.get("tag") or ""))
        colour_tags(
            existing_corpus(),
            [name],
            None if colour in ("", "auto") else colour,
            present_bundles(),
        )
    except KennisError as error:
        return refused_a_post(request, str(error), resolution=error.resolution)
    if from_htmx(request):
        return Response(headers={"HX-Refresh": "true"})
    return RedirectResponse(tag_href(name), status_code=303)


def _refused(request: Request, problem: str, resolution: str | None) -> Response:
    if from_htmx(request):
        return refused_in_the_form(request, _OUTCOME, problem)
    return refused_a_post(request, problem, resolution=resolution)


def _outcome(tagged: Tagged, comment: str | None) -> ShownOutcome:
    (change,) = tagged.changes
    title = change.title or change.handle
    if change.changed:
        return ShownOutcome(
            message=words.tagged_with(title, change.changed), role="role-added"
        )
    if change.commented:
        return ShownOutcome(
            message=words.comment_saved_on(title, comment), role="role-added"
        )
    return ShownOutcome(
        message=words.already_tagged_with(title, change.unchanged),
        role="role-muted",
    )


def _title_of(link: str) -> str:
    """What the dialog says it is tagging: the document's title."""
    from kennis.citing import bundle_member
    from kennis.finding import resolve_document
    from kennis.tagging import bundle_title

    request = request_for(target_of(link))
    if request.bundle is not None:
        _, file = bundle_member(request.bundle, request.handle)
        return bundle_title(file)
    _, document = resolve_document(existing_corpus(), request.handle, None)
    return document.frontmatter.title


__all__ = ["router"]
