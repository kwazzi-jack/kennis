"""What every route of the window answers with, and the shell around it.

The templates and the globals every page's shell draws from, the shapes a
refusal takes for htmx and for a plain form, the form a POST carries, and
the header a write answers with. Shared by `gui/routes/`, which import it
and nothing from one another but `jobs.started`.
"""

from __future__ import annotations

import base64
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Final

from fastapi import Depends, FastAPI, Request, Response
from fastapi.datastructures import FormData
from fastapi.responses import (
    HTMLResponse,
)
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from kennis.context import Context, existing_corpus
from kennis.engine.context.groups import CONTEXT_COLLECTION
from kennis.engine.corpus.collection import Collection
from kennis.engine.corpus.schema import COLLECTION_NAMES
from kennis.engine.docs.versions import project_versions
from kennis.engine.errors import (
    CorpusNotFound,
    KennisError,
    TaskStopped,
)
from kennis.engine.history.history import HistoryEntry
from kennis.engine.history.repository import Repository
from kennis.engine.tags import ANNOTATIONS_SCOPE
from kennis.gui import words
from kennis.gui.icons import icon
from kennis.gui.layout import SIZES, sizes_of
from kennis.gui.outcomes import ShownOutcome
from kennis.gui.pages import (
    ShownVersionProject,
    add_here_address,
    shown_version_choices,
)
from kennis.gui.pane import Pane, pane_now, present_projects
from kennis.gui.preferences import (
    folders_open,
    preferences_of,
)
from kennis.holdings import (
    last_change,
    revision,
)
from kennis.render.words import JOB_KINDS
from kennis.scopes import EVERY_SCOPE
from kennis.service.jobs import Job

_HERE: Final = Path(__file__).parent


def change_said(change: HistoryEntry) -> str:
    """One commit as the strip says it, with how long ago."""
    return words.last_change(
        change.operation,
        change.scope,
        change.summary,
        time.time() - change.when.timestamp(),
    )


def newest_change_said(context: Context) -> str:
    """The corpus's newest commit in the strip's words, or nothing before
    its first: what the corpus-changed dialog says changed."""
    newest = last_change(context)
    return "" if newest is None else change_said(newest)


TEMPLATES: Final = Jinja2Templates(directory=str(_HERE / "templates"))


# Globals rather than per-route context entries: the shell is on every
# page, and not every route builds its context through `frame`.
# The pane's state is a cookie rather than browser storage, so the
# server renders it and the first byte is already right. Read after
# paint from `localStorage`, a collapsed pane would show open and then
# collapse on every page load.
#
# A global **function** taking the request, not a constant and not
# `frame`: it varies per request, so a constant is wrong, and not
# every route builds its context through `frame`, so a value put
# there is undefined on the pages that do not.
_PANE_COOKIE: Final = "pane"


_CLOSED: Final = "closed"


_OPEN: Final = "open"


_INSPECTOR_COOKIE: Final = "inspector"


def _pane_state(request: Request) -> str:
    """`closed` only for exactly that value. Anything can be in a
    cookie, and the default is the state that shows what is there."""
    return _CLOSED if request.cookies.get(_PANE_COOKIE) == _CLOSED else _OPEN


def _inspector_state(request: Request) -> str:
    """The document inspector's, by the pane's rule."""
    return _CLOSED if request.cookies.get(_INSPECTOR_COOKIE) == _CLOSED else _OPEN


def tag_paint(colour: str) -> Markup:
    """The attributes that draw an element in a tag's colour (#627, #629):
    a name of the eight chooses a measured value by the layout's rule; a
    typed hex carries its value for each theme, moved until it is seen."""
    from kennis.engine.tags import is_hex_colour
    from kennis.gui.theme import tag_colour_on

    if not colour:
        return Markup("")
    if not is_hex_colour(colour):
        return Markup('data-tag-colour="{}"').format(colour)
    return Markup(
        'data-tag-custom style="--tag-on-light: {}; --tag-on-dark: {};"'
    ).format(tag_colour_on(colour, "light"), tag_colour_on(colour, "dark"))


TEMPLATES.env.globals["tag_paint"] = tag_paint


# Every preference of this window, rendered onto `<html>` from its
# cookie (`gui/preferences.py`), for the reason the pane's is.
TEMPLATES.env.globals["preferences"] = preferences_of
# Whether a page's folders and regions are drawn open, by the same cookie.
TEMPLATES.env.globals["folders_open"] = folders_open


def _version_choices(request: Request) -> list[ShownVersionProject]:
    """The docs versions the search box offers, ticked by the address.

    A function of the request rather than a value in `_frame`, because
    the box is on every page and not every route builds its context
    there, and because what is ticked is what this address asked (#489).
    """
    try:
        root = existing_corpus().corpus_root
    except KennisError:
        return []
    held = project_versions(Collection(root=root, name="docs").path)
    return shown_version_choices(held, request.query_params.getlist("version"))


TEMPLATES.env.globals["version_choices"] = _version_choices


def _owner_choices(request: Request) -> list[tuple[str, str]]:
    """Whose documents the search box offers, `(value, label)`: everyone's,
    the reader's own, and each pack that owns a document; none while no
    pack does, when the choice would change nothing (boepie's issue,
    2026-12-09). A function of the request for `_version_choices`'s
    reason: the box is on every page."""
    from kennis.holdings import owners_held

    try:
        held = owners_held(existing_corpus())
    except KennisError:
        return []
    packs = sorted(
        {owner for counted in held.values() for owner in counted if owner != "user"}
    )
    if not packs:
        return []
    return [
        ("", words.EVERY_OWNER),
        *((owner, words.owner_choice(owner)) for owner in ("user", *packs)),
    ]


TEMPLATES.env.globals["owner_choices"] = _owner_choices


# The open book, carried whole as a `data:` address rather than served:
# the locked page is answered without the token every static file needs,
# and the stopped page is drawn as the server exits, so neither could
# fetch it. `img-src data:` already admits it. The light version only,
# because `media` on an icon link is not honoured everywhere and the
# white pages read on a dark tab strip too.
TEMPLATES.env.globals["favicon"] = "data:image/svg+xml;base64," + base64.b64encode(
    (_HERE / "static" / "brand" / "favicon.svg").read_bytes()
).decode("ascii")


# The scopes a person may search, in the order they are offered. The
# bundle after the corpus because it is the one that is not always there,
# and the comments last, being notes on the others rather than documents.
SCOPES: Final = (*COLLECTION_NAMES, CONTEXT_COLLECTION, ANNOTATIONS_SCOPE)


def for_the_window(resolution: str | None) -> bool:
    """Whether a refusal's command is worth printing in the window.

    Not a command's `--help`: that is a terminal's answer to someone
    looking at a form, and the window has the dialogs it would lead to.
    A command with no window equivalent - a restore, a claim - stays.
    """
    return bool(resolution) and not str(resolution).rstrip().endswith("--help")


TEMPLATES.env.tests["for_the_window"] = for_the_window

TEMPLATES.env.globals.update(
    {
        "pane_state": _pane_state,
        "inspector_state": _inspector_state,
        "sizes": sizes_of,
        "size_bounds": SIZES,
        "resize_labels": words.RESIZE_LABELS,
        "job_doing": words.JOB_DOING,
        "job_kinds": JOB_KINDS,
        "job_details": words.JOB_DETAILS,
        "open_as_page": words.OPEN_AS_PAGE,
        "cancel_task": words.CANCEL_TASK,
        "pane_now": pane_now,
        "pane_show": words.PANE_SHOW,
        "pane_hide": words.PANE_HIDE,
        "pane_states": words.PANE_STATES,
        "icon": icon,
        "actions": words.ACTIONS,
        "problem_heading": words.PROBLEM_HEADING,
        "skip_to_content": words.SKIP_TO_CONTENT,
        "overridden_by": words.overridden_by,
        "index_now": words.index_now,
        "index_now_label": words.INDEX_NOW,
        "sync_corpus_label": words.SYNC_CORPUS_ACTION,
        "copy_label": words.COPY_LABEL,
        "copied_label": words.COPIED_LABEL,
        "cancel_label": words.CANCEL,
        "more_from": words.more_from,
        "welcome_heading": words.WELCOME_HEADING,
        "welcome": words.WELCOME,
        "welcome_tip": words.WELCOME_TIP,
        "welcome_actions": words.WELCOME_ACTIONS,
        "recents_empty_heading": words.RECENTS_EMPTY_HEADING,
        "recents_empty": words.RECENTS_EMPTY,
        "recents_empty_actions": words.RECENTS_EMPTY_ACTIONS,
        "progress_label": words.PROGRESS_LABEL,
        "note_text_label": words.NOTE_TEXT_LABEL,
        "title_label": words.TITLE_LABEL,
        "group_label": words.GROUP_LABEL,
        "target_label": words.TARGET_LABEL,
        "project_label": words.PROJECT_LABEL,
        "every_project": words.EVERY_PROJECT,
        "owner_label": words.OWNER_LABEL,
        "pack_path_label": words.PACK_PATH_LABEL,
        "index_which_label": words.INDEX_WHICH_LABEL,
        "problem_back": words.PROBLEM_BACK,
        "problem_corpus": words.PROBLEM_CORPUS,
        "palette_title": words.PALETTE_TITLE,
        "settings_heading": words.SETTINGS_HEADING,
        "packs_heading": words.PACKS_HEADING,
        # A pack card's and a project row's buttons, drawn on several pages.
        "pack_own_page": words.PACK_OWN_PAGE,
        "uninstall_pack": words.UNINSTALL_PACK,
        "forget_project": words.FORGET_PROJECT,
        "delete_project": words.DELETE_PROJECT,
        "project_missing": words.PROJECT_MISSING,
        "new_project": words.NEW_PROJECT,
        "project_packs": words.PROJECT_PACKS,
        "index_project": words.INDEX_PROJECT,
        "sync_project": words.SYNC_PROJECT,
        "reset_project": words.RESET_PROJECT,
        # A row menu's name, which the pane's project rows carry on every page.
        "menu_for": words.menu_for,
        "documents_held": words.documents_held,
        "index_every": words.INDEX_EVERY,
        # A function, because the projects vary: a note may go to any.
        "remember_targets": lambda: words.remember_targets(present_projects()),
        # Every job's outcome redraws these where the page has them (#457).
        "shell_redraws": (
            ("strip-status", "/strip/status"),
            ("pane-documents", "/pane/documents"),
            *((f"pane-row-{name}", f"/pane/row/{name}") for name in COLLECTION_NAMES),
        ),
        # And each collection's branch, which exists only once it has been
        # opened, so one never opened is never fetched. A note's answer
        # carries these as well: its other redraws are out of band, but a
        # branch is too costly to draw for a pane that may not show it.
        "branch_redraws": tuple(
            (f"pane-branch-{name}", f"/tree/{name}") for name in COLLECTION_NAMES
        ),
        "palette_pointed": words.PALETTE_POINTED,
        # Tags (#625): the pane, the hit card, the inspector, the tags' pages.
        "tags_heading": words.TAGS_HEADING,
        "tag_passage": words.TAG_PASSAGE,
        "tag_document": words.TAG_DOCUMENT,
        "tag_action": words.TAG_ACTION,
        "tag_names_label": words.TAG_NAMES_LABEL,
        "tag_names_hint": words.TAG_NAMES_HINT,
        "tag_names_help": words.TAG_NAMES_HELP,
        "tags_in_use_label": words.TAGS_IN_USE,
        "tag_count_title": words.TAG_COUNT_TITLE,
        "no_tag_matches": words.NO_TAG_MATCHES,
        "new_tags_label": words.NEW_TAGS,
        "new_tag_colour_label": words.NEW_TAG_COLOUR,
        "tagged_passage_label": words.TAGGED_PASSAGE,
        "search_within_tag": words.SEARCH_WITHIN_TAG,
        "no_tags": words.NO_TAGS,
        "remove_tag": words.REMOVE_TAG,
        "kept_to_tags": words.KEPT_TO_TAGS,
        "show_everything": words.SHOW_EVERYTHING,
        "tag_on_document": words.TAG_ON_DOCUMENT,
        "passage_actions": words.PASSAGE_ACTIONS,
        "copy_passage": words.COPY_PASSAGE,
        "copy_reference": words.COPY_REFERENCE,
        "copied_citation": words.COPIED_CITATION,
        "close_label": words.CLOSE,
        # Annotations (#50): the inspector's section, the dialogs, the button
        # a selection offers.
        "annotations_heading": words.ANNOTATIONS_HEADING,
        "annotate_selection": words.ANNOTATE_SELECTION,
        "selection_actions": words.SELECTION_ACTIONS,
        "no_annotations": words.NO_ANNOTATIONS,
        "comment_label": words.COMMENT_LABEL,
        "comment_hint": words.COMMENT_HINT,
        "save_annotation": words.SAVE_ANNOTATION,
        "delete_annotation": words.DELETE_ANNOTATION,
        "edit_annotation": words.EDIT_ANNOTATION,
        "edit_this_annotation": words.EDIT_THIS_ANNOTATION,
        "annotation_on_document": words.ANNOTATION_ON_DOCUMENT,
        "annotation_detached": words.ANNOTATION_DETACHED,
        "annotation_tags_help": words.ANNOTATION_TAGS_HELP,
        "collection_icons": words.COLLECTION_ICONS,
        "corpus_heading": words.CORPUS_HEADING,
        "context_heading": words.CONTEXT_HEADING,
        "kennis_heading": words.KENNIS_HEADING,
        "corpus_unreadable": words.CORPUS_UNREADABLE,
        "no_context": words.NO_CONTEXT,
        "no_context_tip": words.NO_CONTEXT_TIP,
        "recents_heading": words.RECENTS_HEADING,
        "results_heading": words.RESULTS_HEADING,
        # The words a hit and the key carry. Globals because `hits.html`
        # is drawn by two routes, the page and the fragment.
        "show_passage": words.SHOW_PASSAGE,
        "hide_passage": words.HIDE_PASSAGE,
        "open_at_passage": words.OPEN_AT_PASSAGE,
        "key_summary": words.KEY_SUMMARY,
        "key_low": words.KEY_LOW,
        "key_high": words.KEY_HIGH,
        "key_order": words.KEY_ORDER,
        "key_models": words.key_models,
        "corpus_changed": words.CORPUS_CHANGED,
        "corpus_changed_heading": words.CORPUS_CHANGED_HEADING,
        "corpus_changed_reload": words.CORPUS_CHANGED_RELOAD,
        "corpus_changed_later": words.CORPUS_CHANGED_LATER,
        "service_gone": words.SERVICE_GONE,
        "service_gone_heading": words.SERVICE_GONE_HEADING,
        "service_gone_command": words.SERVICE_GONE_COMMAND,
        "quit_label": words.QUIT,
        "quit_title": words.QUIT_TITLE,
        "activity_heading": words.ACTIVITY_HEADING,
        # The search form is the bar's, on every page, so what it
        # offers is invariant and global; only the search page passes
        # what was asked.
        "everywhere": EVERY_SCOPE,
        "everywhere_label": words.EVERYWHERE_LABEL,
        "scopes": SCOPES,
        "scope_hints": {
            name: words.search_hint_for(name) for name in (EVERY_SCOPE, *SCOPES)
        },
        "scope_label": words.SCOPE_LABEL,
        "mode_choices": words.MODE_CHOICES,
        "mode_label": words.MODE_LABEL,
        "mode_default": words.MODE_DEFAULT,
        "search_action": words.SEARCH_ACTION,
        "search_key_title": words.SEARCH_KEY_TITLE,
        "searching": words.SEARCHING,
        "versions_label": words.VERSIONS_LABEL,
        "current_version": words.CURRENT_VERSION,
        "also_held": words.ALSO_HELD,
        "make_current": words.MAKE_CURRENT,
        "menu_remove_version": words.MENU_REMOVE_VERSION,
        # The menus' words (#739): the pane's collection menu is drawn by
        # every page, the tree's by its own route.
        "menu_open": words.MENU_OPEN,
        "menu_copy": words.MENU_COPY,
        "menu_move": words.MENU_MOVE,
        "menu_add_here": words.MENU_ADD_HERE,
        "menu_index": words.MENU_INDEX,
        "menu_remove": words.MENU_REMOVE,
        "add_here_address": add_here_address,
        # The Add dialog's words, global because its fragments - a
        # preview, a block, a chooser - are drawn by routes of their own.
        "add_tabs_label": words.ADD_TABS_LABEL,
        "required": words.REQUIRED,
        "optional": words.OPTIONAL,
        "empty_prefix": words.EMPTY_PREFIX,
        "prefilled_note": words.PREFILLED_NOTE,
        "looking_up": words.LOOKING_UP,
        "field_labels": words.FIELD_LABELS,
        "field_tips": words.FIELD_TIPS,
        "browse": words.BROWSE,
        "upload_files": words.UPLOAD_FILES,
        "upload_folder": words.UPLOAD_FOLDER,
        "upload_hint": words.UPLOAD_HINT,
        "tip_about": words.tip_about,
        "index_waiting": words.index_waiting,
        "upload_pdf": words.UPLOAD_PDF,
        "upload_typed": words.UPLOAD_TYPED,
        "upload_typed_pdf": words.UPLOAD_TYPED_PDF,
        "upload_clear": words.UPLOAD_CLEAR,
        "upload_said": words.UPLOAD_SAID,
        "another_group": words.ANOTHER_GROUP,
        "block_heading": words.BLOCK_HEADING,
        "check_site": words.CHECK_SITE,
        "line_held": words.LINE_HELD,
        "chooser_heading": words.CHOOSER_HEADING,
        "chooser_up": words.CHOOSER_UP,
        "chooser_cancel": words.CHOOSER_CANCEL,
        "choose_folder": words.CHOOSE_FOLDER,
        "upload_sending": words.UPLOAD_SENDING,
        "upload_sent": words.UPLOAD_SENT,
        "skip_label": words.SKIP,
        "skipped": words.SKIPPED,
        "open_candidate": words.open_candidate,
    }
)


class FormUnread(KennisError):
    """A posted form that could not be read: not a form, cut short, or a
    typed field past a megabyte. Raised in place of Starlette's bare 400,
    which htmx does not draw (#588), so the window's own handler says it:
    in the bar for a task, beside the form otherwise. Nothing was done."""

    default_message = words.FORM_UNREAD


async def form_of(request: Request) -> FormData:
    """A request's form, read on the event loop for a route that is not.

    **Every route is a plain `def`**, which FastAPI runs on a worker thread.
    Nearly all of them touch the disk or start git: a search, a commit, the
    pane's counts on every page (600 ms at a thousand documents), testing a
    backup's every member. In an `async` route each of those stopped the
    whole server, a running job's progress stream included. Reading a form
    is the one thing that has to be awaited, so it is this dependency.
    """
    try:
        return await request.form()
    except StarletteHTTPException as error:
        if error.status_code != 400:
            raise
        raise FormUnread() from error


# A route's form, as a parameter: `form: PostedForm`.
type PostedForm = Annotated[FormData, Depends(form_of)]


# The header a response to this window's own write carries: the commit the
# corpus is at once the write is done.
REVISION_HEADER: Final = "X-Kennis-Revision"


def written[Answer: Response](answer: Answer) -> Answer:
    """`answer`, saying which commit a job of this window's left.

    Only for a job's outcome: the job commits in the background after its
    POST was answered, so `mark_own_writes` saw nothing move. Every write
    made while a request runs is marked there, without the route asking.
    """
    answer.headers[REVISION_HEADER] = revision(existing_corpus()) or ""
    return answer


def _revision_now() -> str | None:
    """The corpus's commit, or None with no corpus or before its first.

    **Not through `holdings.revision`, which reads under the corpus's reader
    lock.** That lock waits for a publish, so with a terminal's
    `kennis corpus add` holding the corpus every post from the window waited
    for it to finish - and a test holding the corpus until its post was
    answered never ended.
    One ref is read, and git moves a ref atomically, so no lock is needed
    to see a whole commit.
    """
    try:
        return Repository(existing_corpus().corpus_root).head()
    except CorpusNotFound:
        return None


def mark_own_writes(app: FastAPI) -> None:
    """Answer every request that moved the corpus's commit with that commit.

    The dialog saying something *else* changed the corpus compares the
    revision on focus with the one the page last knew, and `revision.js`
    moves the page's revision to this header's value. Each route once
    called `written` itself, and most did not: a tag or an annotation made
    in a tab asked that same tab to reload (#774). Decided here, once, by
    whether the commit moved, so a route added later cannot forget.

    **Only when it moved.** A post that wrote nothing carries no header: one
    that did would hide a terminal's write made since the page was drawn,
    and a search answering it would hide one behind a keystroke. A terminal
    write landing during this window's own request is taken as the
    window's; that interval is one request long.
    """

    @app.middleware("http")
    async def mark_written(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return await call_next(request)
        before = await run_in_threadpool(_revision_now)
        answer = await call_next(request)
        after = await run_in_threadpool(_revision_now)
        if after is not None and after != before:
            answer.headers[REVISION_HEADER] = after
        return answer


def _drawn_at() -> str:
    """The commit the corpus is at as a page is drawn, or "" with none.

    The page's own timestamp, in the only unit that matters here, compared
    on focus by `revision.js`. A function every template calls rather than a
    value each route passes: the document and Activity pages passed none, so
    each read as changed on its first focus - the reload notice Brian saw
    after opening a link in a new tab (2026-10-27).

    Only a missing corpus is answered with "": a configuration that will
    not load raises, as the route's own read of it once did, so the page
    that names the bad value is drawn instead (`problem.html` draws no
    commit).
    """
    try:
        return revision(existing_corpus()) or ""
    except CorpusNotFound:
        return ""


TEMPLATES.env.globals["drawn_at"] = _drawn_at


def problem_page(request: Request, error: KennisError) -> HTMLResponse:
    """A domain failure as a page.

    Design section 20: the engine raises, and each front end turns it
    into what that front end has - an exit code, a tool error, or this.
    """
    return TEMPLATES.TemplateResponse(
        request,
        "problem.html",
        {"problem": str(error), "resolution": error.resolution},
        status_code=404,
    )


def current_page(request: Request) -> str | None:
    """The window page an htmx request was sent from, as a path and query
    to ask it for again (#49): htmx's `HX-Current-URL`, and None when that
    is not a path in this window."""
    from urllib.parse import urlsplit

    current = urlsplit(request.headers.get("HX-Current-URL", ""))
    path = current.path
    if current.scheme not in ("http", "https") or not path.startswith("/"):
        return None
    if path.startswith("//"):
        return None
    return f"{path}?{current.query}" if current.query else path


def from_htmx(request: Request) -> bool:
    """Whether htmx sent this, and so wants a fragment rather than a page."""
    return request.headers.get("hx-request") == "true"


def refused_a_post(
    request: Request, problem: str, *, resolution: str | None = None
) -> HTMLResponse:
    """A refusal in the panel for htmx, and as a page for a plain form.

    A plain form's browser replaces the page with whatever comes back,
    so a fragment there is a page with no window around it (#412).
    """
    if from_htmx(request):
        return refused(request, problem, resolution=resolution)
    return TEMPLATES.TemplateResponse(
        request, "problem.html", {"problem": problem, "resolution": resolution}
    )


# Said by a refusal answered inside a dialog's form, so `dialog.js`
# leaves the dialog open with what was typed still in it.
REFUSED_HEADER = "X-Kennis-Refused"


def refused_in_the_form(request: Request, place: str, problem: str) -> HTMLResponse:
    """A refusal the reader can correct, answered at `place` above the
    still-filled fields rather than on the bar with the dialog closed.

    What was typed is corrected where it was typed; the bar is for work
    that could not start or failed (#475). Without a script there is no
    dialog to keep, so it is the refusal page every plain form gets.
    """
    if not from_htmx(request):
        return refused_a_post(request, problem)
    answer = refused(request, problem)
    answer.headers["HX-Retarget"] = place
    answer.headers["HX-Reswap"] = "innerHTML"
    answer.headers[REFUSED_HEADER] = "true"
    return answer


def job_state(job: Job) -> str:
    if job.state == "queued":
        return words.JOB_QUEUED
    if not job.done.is_set():
        return words.JOB_RUNNING
    if isinstance(job.error, TaskStopped):
        return words.JOB_CANCELLED
    return words.JOB_FAILED if job.failed else words.JOB_FINISHED


@dataclass(frozen=True, slots=True)
class StatusItem:
    """One fact on the status bar: an icon and a short value, with a label
    a screen reader hears in place of the icon, and the whole sentence as
    the tooltip. `code` sets the value as something to be read verbatim."""

    kind: str
    value: str
    label: str = ""
    title: str = ""
    role: str = ""
    code: bool = False
    # What indexing it would index, for the item that waits: one
    # collection behind is indexed alone, more is every collection.
    collection: str = ""

    @property
    def icon(self) -> str:
        return words.STATUS_ICONS[self.kind]


def _strip_status(pane: Pane) -> list[StatusItem]:
    """Where the corpus stands, from the pane the page already drew.

    Plan 11b's four: the commit, what is searchable, what needs indexing,
    and the last change. The second and third are one collection count and
    one document count, because a person deciding whether to index asks
    how much, and a collection that is behind may be behind by one note.
    """
    states = [row.state for row in pane.collections]
    reached = sum(state in ("current", "behind") for state in states)
    items: list[StatusItem] = []
    change = pane.last_change
    if change is not None:
        said = change_said(change)
        items.append(
            StatusItem(
                "change",
                said,
                label=words.LAST_CHANGE_LABEL,
                title=f"{words.LAST_CHANGE_LABEL} {said}",
            )
        )
        commit = change.commit[:7]
        items.append(
            StatusItem(
                "commit",
                commit,
                label=words.CORPUS_AT_LABEL,
                title=words.corpus_at(commit),
                code=True,
            )
        )
    items.append(
        StatusItem(
            "searchable",
            words.searchable_short(reached, len(states)),
            title=words.searchable_summary(searchable=reached, total=len(states)),
        )
    )
    if pane.waiting:
        behind = [row.collection for row in pane.collections if row.state == "behind"]
        items.append(
            StatusItem(
                "waiting",
                words.to_index(pane.waiting),
                title=(
                    f"{words.index_now(behind)}: "
                    f"{words.documents_waiting(pane.waiting)}"
                ),
                role="warning",
                collection=behind[0] if len(behind) == 1 else "",
            )
        )
    return items


# Where the corpus stands, on every page's bar. The job beside it is
# `routes/jobs.py`'s `bar_job`, which needs the job's outcome.
TEMPLATES.env.globals["strip_status"] = _strip_status


def refused(
    request: Request,
    problem: str,
    *,
    resolution: str | None = None,
    role: str = "role-warning",
    state: str = "",
) -> HTMLResponse:
    """A refusal inside the panel, not as a page.

    The form the person filled in is still on the page behind this, and
    replacing the page would lose what they typed. `PublishRefused` is
    the case that makes it matter: something else changed the same
    documents meanwhile, nothing was changed, and the answer is to run it
    again. A job that
    failed says so in the error role, which the status bar reads as its
    state.
    """
    return TEMPLATES.TemplateResponse(
        request,
        "outcome.html",
        {
            "outcome": ShownOutcome(message=problem, role=role, resolution=resolution),
            "state": state,
        },
    )


def action_page(
    request: Request, path: str, form_template: str, context: dict[str, object]
) -> HTMLResponse:
    """An action's form: a dialog when htmx asks, a page otherwise.

    **One route per action.** The bar's link, and any later entrance,
    is an ordinary link to `path`. htmx fetches it into `#dialog`; a
    reader without a script follows it and gets the same form inside
    the whole window. Both render `form_template`, so the form is
    written once.
    """
    shown = {
        "title": words.ACTION_TITLES[path],
        "form_template": form_template,
        **context,
    }
    if request.headers.get("hx-request") == "true":
        return TEMPLATES.TemplateResponse(request, "dialog.html", shown)
    return TEMPLATES.TemplateResponse(request, "action-page.html", shown)
