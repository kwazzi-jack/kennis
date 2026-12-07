"""The corpus browsed: its holdings, a collection's page, the pane's tree,
and a move made from it.
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Request, Response
from fastapi.responses import (
    HTMLResponse,
    RedirectResponse,
)

from kennis.context import existing_corpus
from kennis.engine.context.groups import CONTEXT_COLLECTION
from kennis.engine.context.projects import project_named
from kennis.engine.corpus.collection import Collection
from kennis.engine.corpus.schema import COLLECTION_NAMES
from kennis.engine.docs.versions import pages_of_version, project_versions
from kennis.engine.errors import (
    KennisError,
    PackNotInstalled,
    UnknownCollection,
)
from kennis.engine.history.history import what_a_return_changes
from kennis.engine.history.outofband import OutOfBandChange
from kennis.engine.history.repository import Repository
from kennis.gui import words
from kennis.gui.pages import (
    known_groups,
    shown_pack,
    shown_rows,
    shown_tree,
)
from kennis.gui.pane import bundle_folders
from kennis.gui.responses import (
    TEMPLATES,
    PostedForm,
    action_page,
    from_htmx,
    problem_page,
    refused,
    refused_a_post,
    written,
)
from kennis.gui.routes.jobs import started
from kennis.holdings import (
    holdings,
    installed_packs,
    missing_pack_papers,
)
from kennis.operations import (
    copy_a_document,
    make_docs_version_current,
    move_a_document,
    remove_a_document,
    remove_docs_version,
    restore_a_document,
    return_corpus_to,
    uninstall_a_pack,
)
from kennis.render.citations import style_path
from kennis.render.words import (
    count_of,
    describe_change,
    describe_return_changes,
    describe_returned,
)
from kennis.service.jobs import Jobs

router = APIRouter()


def _as_task[T](request: Request, kind: str, work: Callable[[], T]) -> T:
    """Run one write as a task Activity lists, under the kind the service
    gives the command line's same call (#733), answering here as before."""
    jobs: Jobs = request.app.state.jobs
    return jobs.run_here(kind, lambda events: work())


def _tree(
    request: Request,
    collection: str,
    *,
    problem: str | None = None,
    notes: tuple[str, ...] = (),
    moved: bool = False,
) -> HTMLResponse:
    """One collection's branch of the pane, with a refusal at its head, or
    what a move from it put back."""
    return TEMPLATES.TemplateResponse(
        request,
        "tree.html",
        {
            "tree": shown_tree(existing_corpus(), collection),
            "problem": problem,
            "notes": notes,
            "moved": moved,
            "attention_only": words.ATTENTION_ONLY,
        },
    )


@router.post("/docs/current")
def make_a_version_current(request: Request, form: PostedForm) -> Response:
    """Search this version of a docs project by default (#489), chosen
    from its folder's menu in the tree."""
    project = str(form.get("project") or "")
    version = str(form.get("version") or "")
    try:
        _as_task(
            request,
            "version",
            lambda: make_docs_version_current(existing_corpus(), project, version),
        )
    except KennisError as error:
        if from_htmx(request):
            return _tree(request, "docs", problem=str(error))
        return refused_a_post(request, str(error), resolution=error.resolution)
    if from_htmx(request):
        return written(_tree(request, "docs"))
    return RedirectResponse("/collection/docs", status_code=303)


@router.get("/docs/remove-version")
def ask_to_remove_a_version(
    request: Request, project: str = "", version: str = ""
) -> HTMLResponse:
    """What removing a version of a docs project would remove, and the
    form that removes it (#489): reached from the version's menu in the
    tree, so nothing goes on one click."""
    docs_root = Collection(root=existing_corpus().corpus_root, name="docs").path
    try:
        pages = pages_of_version(docs_root, project, version)
    except KennisError as error:
        return problem_page(request, error)
    current = project_versions(docs_root)[project].current == version
    return action_page(
        request,
        "/docs/remove-version",
        "forms/remove-version.html",
        {
            "project": project,
            "version": version,
            "removing": words.removing_version(
                project, version, pages, current=current
            ),
            "remove_version_action": words.REMOVE_VERSION_ACTION,
        },
    )


@router.post("/docs/remove-version")
def remove_a_version(request: Request, form: PostedForm) -> Response:
    """Remove every page of one version of a docs project, and redraw the
    docs branch of the pane, whose counts it changed."""
    project = str(form.get("project") or "")
    version = str(form.get("version") or "")
    try:
        _as_task(
            request,
            "version",
            lambda: remove_docs_version(existing_corpus(), project, version),
        )
    except KennisError as error:
        if from_htmx(request):
            return _tree(request, "docs", problem=str(error))
        return refused_a_post(request, str(error), resolution=error.resolution)
    if from_htmx(request):
        return written(_tree(request, "docs", moved=True))
    return RedirectResponse("/collection/docs", status_code=303)


@router.get("/corpus")
def serve_corpus(request: Request) -> HTMLResponse:
    context = existing_corpus()
    held = holdings(context)
    style = style_path(context.settings.literature.citation_style)
    missing = missing_pack_papers(context)
    packs = [shown_pack(one, style, missing) for one in installed_packs(context)]
    return TEMPLATES.TemplateResponse(
        request,
        "corpus.html",
        {
            "rows": shown_rows(held),
            "holdings_columns": words.HOLDINGS_COLUMNS,
            "empty": not any(holding.documents for holding in held),
            "packs": packs,
            # Said beside each region's heading, so a closed one says what
            # it holds.
            "documents_count": count_of(
                sum(holding.documents for holding in held), "document"
            ),
            "packs_count": count_of(len(packs), "pack"),
            "collections_heading": words.COLLECTIONS_HEADING,
            "nothing_held": words.NOTHING_HELD,
            "no_packs": words.NO_PACKS,
        },
    )


@router.get("/packs")
def serve_packs(request: Request) -> HTMLResponse:
    """Every installed pack as a card that opens on what it contains: where
    the pane's Packs entry goes, since the corpus page's region of them
    starts closed."""
    context = existing_corpus()
    style = style_path(context.settings.literature.citation_style)
    missing = missing_pack_papers(context)
    return TEMPLATES.TemplateResponse(
        request,
        "packs.html",
        {
            "packs": [
                shown_pack(one, style, missing) for one in installed_packs(context)
            ],
            "no_packs": words.NO_PACKS,
        },
    )


@router.get("/packs/{pack_id}/uninstall")
def ask_to_uninstall_a_pack(request: Request, pack_id: str) -> HTMLResponse:
    """What uninstalling the pack does, and the form that does it, so
    nothing goes on one click."""
    held = {one.state.pack_id: one for one in installed_packs(existing_corpus())}
    if pack_id not in held:
        return problem_page(request, _not_installed(pack_id))
    declaration = held[pack_id].declaration
    name = declaration.pack.name if declaration else pack_id
    return action_page(
        request,
        "/packs/uninstall",
        "forms/uninstall-pack.html",
        {
            "pack_id": pack_id,
            "uninstalling": words.uninstalling_pack(name, pack_id),
            "uninstall_pack_action": words.UNINSTALL_PACK_ACTION,
        },
    )


@router.post("/packs/{pack_id}/uninstall")
def uninstall_a_pack_here(request: Request, pack_id: str) -> Response:
    """Drop the pack from the store, as `kennis pack uninstall` does, as a
    task: its outcome says the documents stay and offers Sync, as an
    install's offers it, and runs no sync itself (Brian, 2026-11-04)."""
    context = existing_corpus()
    if pack_id not in {one.state.pack_id for one in installed_packs(context)}:
        return problem_page(request, _not_installed(pack_id))
    return started(
        request,
        "pack-uninstall",
        lambda events: uninstall_a_pack(context, pack_id, events=events),
    )


def _not_installed(pack_id: str) -> PackNotInstalled:
    return PackNotInstalled(f"no pack called '{pack_id}' is installed")


@router.get("/packs/{pack_id}")
def serve_pack_contents(request: Request, pack_id: str) -> HTMLResponse:
    """What one installed pack contains, as `kennis pack show` says it."""
    context = existing_corpus()
    held = {one.state.pack_id: one for one in installed_packs(context)}
    if pack_id not in held:
        return problem_page(request, _not_installed(pack_id))
    style = style_path(context.settings.literature.citation_style)
    return TEMPLATES.TemplateResponse(
        request,
        "pack-contents.html",
        {"pack": shown_pack(held[pack_id], style, missing_pack_papers(context))},
    )


@router.get("/collection/{collection}")
def serve_collection(request: Request, collection: str) -> HTMLResponse:
    context = existing_corpus()
    if collection not in COLLECTION_NAMES:
        return problem_page(
            request, UnknownCollection(words.unknown_collection(collection))
        )
    tree = shown_tree(context, collection)
    # An unreadable document is listed with no identifier to open (11f).
    every = [
        *tree.top.entries,
        *(entry for branch in tree.branches for entry in branch.beneath()),
    ]
    unreadable = sum(1 for entry in every if not entry.document_id)
    held = next(h for h in holdings(context) if h.collection == collection)
    return TEMPLATES.TemplateResponse(
        request,
        "collection.html",
        {
            "collection": collection,
            "tree": tree,
            "summary": words.describe_count(held),
            "unreadable": words.unreadable_note(unreadable),
        },
    )


@router.get("/tree/{collection}")
def serve_tree(request: Request, collection: str, project: str = "") -> HTMLResponse:
    """One collection's documents, or the bundle's, for the pane.

    Fetched when the reader opens it, never drawn with the page:
    every document costs about 0.7 ms to list, which on every page
    load would be most of a second at a thousand documents.
    """
    if collection == CONTEXT_COLLECTION:
        try:
            bundle = project_named(project).bundle
        except KennisError as error:
            return refused(request, str(error))
        return TEMPLATES.TemplateResponse(
            request,
            "tree-context.html",
            {"folders": bundle_folders(bundle), "project": project},
        )
    if collection not in COLLECTION_NAMES:
        return refused(request, words.unknown_collection(collection))
    return _tree(request, collection)


@router.get("/move")
def ask_where_to_move(
    request: Request, collection: str = "", document: str = ""
) -> HTMLResponse:
    """Which group to refile one document into: the tree menu's entry opens
    this dialog, since a menu holds no form (#739)."""
    if collection not in COLLECTION_NAMES or collection == "docs":
        return refused(request, words.unknown_collection(collection))
    context = existing_corpus()
    held = Collection(root=context.corpus_root, name=collection)
    try:
        found = held.resolve(document)
    except KennisError as error:
        return problem_page(request, error)
    return action_page(
        request,
        "/move",
        "forms/move-document.html",
        {
            "collection": collection,
            "document_id": found.id,
            "moving": words.moving_document(found.frontmatter.title, collection),
            "groups": known_groups(context, [collection]),
            "move_group_label": words.MOVE_GROUP_LABEL,
            "move_group_empty": words.MOVE_GROUP_EMPTY,
            "move_action": words.MOVE_ACTION,
        },
    )


@router.post("/move")
def move_from_the_tree(request: Request, form: PostedForm) -> Response:
    """Refile one document into the group typed in its menu.

    htmx gets the collection's branch redrawn, so the reader sees the
    document where it now is; a plain form returns to the collection's
    page. A refusal - a group that leaves the collection, a docs page,
    a busy corpus - is drawn at the head of the same branch.
    """
    collection = str(form.get("collection") or "")
    if collection not in COLLECTION_NAMES:
        return refused_a_post(request, words.unknown_collection(collection))
    handle = str(form.get("document") or "")
    group = str(form.get("group") or "").strip()
    context = existing_corpus()
    held = Collection(root=context.corpus_root, name=collection)
    restored: list[OutOfBandChange] = []
    try:
        _as_task(
            request,
            "move",
            lambda: move_a_document(
                context, held, held.resolve(handle), group=group, restored=restored
            ),
        )
    except KennisError as error:
        if from_htmx(request):
            return _tree(request, collection, problem=str(error))
        return refused_a_post(request, str(error), resolution=error.resolution)
    if from_htmx(request):
        notes = tuple(describe_change(change) for change in restored)
        return written(_tree(request, collection, notes=notes, moved=True))
    return RedirectResponse(f"/collection/{collection}", status_code=303)


@router.post("/copy")
def copy_from_the_tree(request: Request, form: PostedForm) -> Response:
    """Copy one document into a note of the person's, by the sequence
    `corpus copy` runs, and open the copy - the version they can edit
    (#514). A navigation whether or not htmx is there, so the form is a
    plain one and a refusal is a page."""
    collection = str(form.get("collection") or "")
    if collection not in COLLECTION_NAMES:
        return refused_a_post(request, words.unknown_collection(collection))
    try:
        copied = _as_task(
            request,
            "copy",
            lambda: copy_a_document(
                existing_corpus(), str(form.get("document") or ""), collection
            ),
        )
    except KennisError as error:
        return refused_a_post(request, str(error), resolution=error.resolution)
    return RedirectResponse(f"/document/notes/{copied.id}", status_code=303)


@router.get("/document/remove")
def ask_to_remove_a_document(
    request: Request, collection: str = "", document: str = ""
) -> HTMLResponse:
    """What removing one document would remove, and the form that removes
    it: reached from the document's menu in the tree, so nothing goes on
    one click."""
    if collection not in COLLECTION_NAMES:
        return refused(request, words.unknown_collection(collection))
    held = Collection(root=existing_corpus().corpus_root, name=collection)
    try:
        found = held.resolve(document)
    except KennisError as error:
        return problem_page(request, error)
    return action_page(
        request,
        "/document/remove",
        "forms/remove-document.html",
        {
            "collection": collection,
            "document_id": found.id,
            "removing": words.removing_document(found.frontmatter.title, collection),
            "remove_document_action": words.REMOVE_DOCUMENT_ACTION,
        },
    )


@router.post("/document/remove")
def remove_from_the_tree(request: Request, form: PostedForm) -> Response:
    """Remove one document by the sequence `corpus remove` runs, and redraw
    its collection's branch, whose counts it changed."""
    collection = str(form.get("collection") or "")
    if collection not in COLLECTION_NAMES:
        return refused_a_post(request, words.unknown_collection(collection))
    context = existing_corpus()
    held = Collection(root=context.corpus_root, name=collection)
    try:
        _as_task(
            request,
            "remove",
            lambda: remove_a_document(
                context, held, held.resolve(str(form.get("document") or ""))
            ),
        )
    except KennisError as error:
        if from_htmx(request):
            return _tree(request, collection, problem=str(error))
        return refused_a_post(request, str(error), resolution=error.resolution)
    if from_htmx(request):
        return written(_tree(request, collection, moved=True))
    return RedirectResponse(f"/collection/{collection}", status_code=303)


@router.get("/corpus/return")
def ask_to_return(request: Request, commit: str = "") -> HTMLResponse:
    """What returning the corpus to a point would put back, remove and
    change, by document, and the form that does it - none when the
    documents are already as they were there."""
    try:
        changes = what_a_return_changes(
            Repository(existing_corpus().corpus_root), commit
        )
    except KennisError as error:
        return problem_page(request, error)
    return action_page(
        request,
        "/corpus/return",
        "forms/return.html",
        {
            "commit": changes.commit,
            "lines": describe_return_changes(changes),
            "nothing": changes.nothing,
            "return_explained": words.RETURN_EXPLAINED,
            "return_action": words.RETURN_ACTION,
        },
    )


@router.post("/corpus/return")
def return_the_corpus(request: Request, form: PostedForm) -> Response:
    """Return the corpus by the sequence `corpus return` runs, and say what
    it did, offering the index, which still holds what was searched before.

    A page whether htmx asked or not: the form is a plain one, because what
    follows a return is a decision about the index, not a fragment."""
    try:
        returned = _as_task(
            request,
            "return",
            lambda: return_corpus_to(existing_corpus(), str(form.get("commit") or "")),
        )
    except KennisError as error:
        return refused_a_post(request, str(error), resolution=error.resolution)
    changed = bool(returned.added or returned.removed or returned.changed)
    return written(
        TEMPLATES.TemplateResponse(
            request,
            "returned.html",
            {
                "returned_heading": words.RETURNED_HEADING,
                "returned": words.returned(
                    describe_returned(
                        returned.commit,
                        added=returned.added,
                        removed=returned.removed,
                        changed=returned.changed,
                    )
                ),
                "changed": changed,
                "returned_index": words.RETURNED_INDEX,
                "index_now": words.INDEX_NOW,
            },
        )
    )


@router.post("/corpus/restore")
def put_back(request: Request, form: PostedForm) -> Response:
    """Put back one document a removal took, as it was just before, by the
    sequence `corpus restore` runs; then the Activity page again."""
    try:
        _as_task(
            request,
            "restore",
            lambda: restore_a_document(
                existing_corpus(),
                str(form.get("document") or ""),
                commit=str(form.get("commit") or ""),
            ),
        )
    except KennisError as error:
        return refused_a_post(request, str(error), resolution=error.resolution)
    return written(RedirectResponse("/activity", status_code=303))
