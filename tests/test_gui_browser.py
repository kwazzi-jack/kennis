"""The window in a real browser: what the rest of the suite cannot see.

Every other GUI test reads markup or a stylesheet as text. That proves the
server says the right thing; it cannot prove the page *does* it - that htmx
swaps the results in, that a script reads the header it is meant to, that a
style rule is not overridden by another one. Several defects were found by
walking the interface in a headless browser and were invisible in the
source (#340, #351, #371); this keeps those walks.

**Deselected by default**, with the `browser` marker, because it needs a
browser: `uv sync --group browser`, then `uv run playwright install
chromium`, then `uv run pytest -m browser`. `KENNIS_TEST_CHROMIUM` names a
Chromium to use instead of Playwright's own.

Each test is one thing a person does, with the server and the browser as
they would run them: the service, started as `kennis gui` starts it.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import uvicorn
from click.testing import CliRunner
from fastapi import FastAPI

from kennis.cli.__main__ import main
from kennis.context import existing_corpus
from kennis.engine.frontmatter import split_frontmatter
from kennis.engine.tags import colour_of
from kennis.gui import words
from kennis.gui.app import new_token
from kennis.render.words import JOB_KINDS
from kennis.service.app import build_service_app
from kennis.service.serve import ANY_PORT, HOST, port_of

playwright = pytest.importorskip("playwright.sync_api")

pytestmark = pytest.mark.browser

# Long enough for a cold Chromium on a loaded CI runner; a passing check is
# over in well under a second.
_WAIT_MS = 10_000


@pytest.fixture
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    run = CliRunner()
    assert run.invoke(main, ["corpus", "init"]).exit_code == 0
    source = tmp_path / "sources" / "calibration.md"
    source.parent.mkdir(parents=True)
    source.write_text(
        "# Calibration\n\nAntenna gains drift on long tracks.\n\n"
        "The model is $$g(t) = g_0 e^{i \\phi(t)}$$\n\n"
        "| Source | Flux |\n|---|---|\n| J1000+30 | 4 |\n",
        encoding="utf-8",
    )
    assert run.invoke(main, ["corpus", "add", "-n", str(source)]).exit_code == 0
    assert run.invoke(main, ["corpus", "index"]).exit_code == 0
    return tmp_path


@pytest.fixture
def served(corpus: Path) -> Iterator[tuple[str, FastAPI]]:
    """The address `kennis gui` prints, token and all, for the service's
    application served on a thread of this process, and that application.

    In this process rather than a real service's, so a test's stand-in for
    a lookup reaches the server and the network guard (#495) holds there:
    a service process has neither, and a preview test reached arXiv. The
    process itself is the `service` suite's (`test_service_process.py`).
    """
    token = new_token()
    stopping = threading.Event()
    app = build_service_app(token, existing_corpus().corpus_root, on_stop=stopping.set)
    server = uvicorn.Server(
        uvicorn.Config(app, host=HOST, port=ANY_PORT, log_level="warning")
    )
    runner = threading.Thread(target=server.run, daemon=True)
    runner.start()
    port = port_of(server)
    yield f"http://{HOST}:{port}/?token={token}", app
    # As the service's own stop does, so no window's stream holds the
    # server open past the test.
    app.state.presence.end()
    server.should_exit = True
    runner.join(timeout=10)


@pytest.fixture
def address(served: tuple[str, FastAPI]) -> str:
    return served[0]


def _benign(text: str) -> bool:
    """Chromium's own note that a page's cross-fade was cut short by the
    next navigation - a test clicks faster than a person. It is the
    browser's, not any script of kennis's - the cross-fade is CSS's
    `@view-transition`, and no script here starts one - and nothing was lost
    by it. Only this message is let through."""
    return text.startswith("Transition was aborted because of invalid state")


@pytest.fixture
def page(address: str) -> Iterator[object]:
    """A tab that has opened the address, failing the test on any error the
    page's own scripts raise or the console reports."""
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=os.environ.get("KENNIS_TEST_CHROMIUM") or None
        )
        # A context of its own, so a test can open a second tab in it: two
        # tabs of one browser profile, which share a worker.
        tab = browser.new_context().new_page()
        problems: list[str] = []
        # Both channels: Chromium reports the cut-short cross-fade as a
        # console line on one navigation and as an uncaught error on another.
        tab.on(
            "pageerror",
            lambda error: (
                problems.append(str(error)) if not _benign(str(error)) else None
            ),
        )
        tab.on(
            "console",
            lambda message: (
                problems.append(message.text)
                if message.type == "error" and not _benign(message.text)
                else None
            ),
        )
        tab.goto(address)
        yield tab
        browser.close()
        assert problems == []


def test_the_page_is_drawn_in_the_theme(page: playwright.Page) -> None:
    """The stylesheet arrived and applied: the ground is the theme's, not
    the browser's white."""
    ground = page.evaluate("getComputedStyle(document.body).backgroundColor")

    assert ground not in ("rgba(0, 0, 0, 0)", "rgb(255, 255, 255)")


def test_the_bar_draws_the_book_in_each_theme(page: playwright.Page) -> None:
    """The book is a background the theme block chooses, so a test of the
    source can say only that a variable exists. Here it is resolved: drawn
    at a size, and a different drawing on a dark system than a light."""
    drawn: dict[str, str] = {}
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme)
        book = page.locator(".wordmark .book")
        box = book.bounding_box()
        assert box is not None and box["width"] >= 16 and box["height"] >= 16
        drawn[scheme] = book.evaluate(
            "element => getComputedStyle(element).backgroundImage"
        )
        assert drawn[scheme].startswith('url("data:image/svg+xml,'), drawn[scheme][:40]
    assert drawn["light"] != drawn["dark"]


def test_typing_a_search_draws_its_results(page: playwright.Page) -> None:
    page.fill("input[name=q]", "antenna")

    page.wait_for_selector("#hits .hit", timeout=_WAIT_MS)

    assert "Antenna gains drift" in page.inner_text("#hits")


def test_a_live_search_is_announced_and_titled(page: playwright.Page) -> None:
    """Results swapped in without a navigation: a screen reader heard
    nothing and the tab still said "kennis"."""
    page.fill("input[name=q]", "antenna")
    page.wait_for_selector("#hits .hit", timeout=_WAIT_MS)
    page.wait_for_function(
        "document.getElementById('hits-status').textContent !== ''",
        timeout=_WAIT_MS,
    )

    assert "antenna" in page.title()
    assert page.inner_text("#hits .summary") in page.text_content("#hits-status")


def test_the_first_tab_stop_skips_to_the_content(page: playwright.Page) -> None:
    first = page.evaluate(
        'document.querySelector(\'a[href], button:not([tabindex="-1"]), '
        'input, select, textarea, [tabindex]:not([tabindex="-1"])\').className'
    )
    assert first == "skip-link"

    page.focus(".skip-link")
    page.keyboard.press("Enter")
    assert page.evaluate("document.activeElement.id") == "main"


def test_a_document_is_typeset(page: playwright.Page) -> None:
    page.fill("input[name=q]", "antenna")
    page.wait_for_selector("#hits .hit a.title", timeout=_WAIT_MS)

    page.click("#hits .hit a.title")

    page.wait_for_selector(".katex", timeout=_WAIT_MS)


def test_a_document_s_table_has_its_cells_kept_apart(page: playwright.Page) -> None:
    """Left to the browser a table had no padding and no rules, and its
    cells ran together: "J1000+30 4"."""
    page.fill("input[name=q]", "antenna")
    page.wait_for_selector("#hits .hit a.title", timeout=_WAIT_MS)
    page.click("#hits .hit a.title")
    page.wait_for_selector("article td", timeout=_WAIT_MS)

    cell = page.evaluate(
        "(() => { const s = getComputedStyle(document.querySelector('article td'));"
        " return [s.paddingRight, s.borderBottomWidth]; })()"
    )

    assert cell[0] != "0px"
    assert cell[1] != "0px"


def test_a_note_written_here_is_not_announced_as_someone_else_s(
    page: playwright.Page,
) -> None:
    """The banner names writers other than this window (#311). Its own
    note does not reload the page, so the page's revision has to move
    with it, or the next focus calls the note a change from elsewhere."""
    page.click("a[href='/remember']")
    page.wait_for_selector("#dialog textarea[name=text]", timeout=_WAIT_MS)
    page.fill("#dialog textarea[name=text]", "Deconvolution needs a clean beam.")

    _wait_for_htmx(page, "#dialog form")
    page.click("#dialog button[type=submit]")
    page.wait_for_selector("#dialog .role-operation", timeout=_WAIT_MS)
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.wait_for_timeout(500)

    assert not page.evaluate("document.getElementById('corpus-changed').open")


def test_after_a_note_focus_is_back_in_the_box(page: playwright.Page) -> None:
    """The submit button is disabled while the write runs, so focus fell
    to the page behind the dialog and the next keystroke went nowhere."""
    page.click("a[href='/remember']")
    page.wait_for_selector("#dialog textarea[name=text]", timeout=_WAIT_MS)
    page.fill("#dialog textarea[name=text]", "Phase closure holds per triangle.")

    _wait_for_htmx(page, "#dialog form")
    page.click("#dialog button[type=submit]")
    page.wait_for_selector("#dialog .role-operation", timeout=_WAIT_MS)
    page.wait_for_timeout(200)

    assert page.evaluate("document.activeElement.id") == "remember-text"


def test_the_note_dialog_s_fields_are_one_line_tall(page: playwright.Page) -> None:
    """A labelled field took the row's flex basis as its height, and the
    Title and Group fields were drawn 190px tall."""
    page.click("a[href='/remember']")
    page.wait_for_selector("#dialog input[name=title]", timeout=_WAIT_MS)

    height = page.evaluate(
        "document.querySelector('#dialog input[name=title]').offsetHeight"
    )

    assert height < 60


def test_a_write_from_a_terminal_is_announced(page: playwright.Page) -> None:
    source = Path(os.environ["KENNIS_CORPUS_ROOT"]).parent / "sources" / "imaging.md"
    source.write_text("# Imaging\n\nDeconvolution.\n", encoding="utf-8")
    assert CliRunner().invoke(main, ["corpus", "add", "-n", str(source)]).exit_code == 0

    page.evaluate("window.dispatchEvent(new Event('focus'))")

    page.wait_for_selector("#corpus-changed[open]", timeout=_WAIT_MS)
    said = page.inner_text("#corpus-changed")
    assert words.CORPUS_CHANGED in said
    # What changed, in the strip's words: the terminal's add.
    assert page.inner_text("#corpus-changed [data-change]").strip()


def _a_terminal_writes(name: str) -> None:
    source = Path(os.environ["KENNIS_CORPUS_ROOT"]).parent / "sources" / f"{name}.md"
    source.write_text(f"# {name}\n\nWritten elsewhere.\n", encoding="utf-8")
    assert CliRunner().invoke(main, ["corpus", "add", "-n", str(source)]).exit_code == 0


def test_not_now_closes_and_is_not_asked_again_for_the_same_change(
    page: playwright.Page,
) -> None:
    _a_terminal_writes("first")
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.wait_for_selector("#corpus-changed[open]", timeout=_WAIT_MS)

    page.click("#corpus-changed button[data-later]")
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.wait_for_timeout(500)
    assert not page.evaluate("document.getElementById('corpus-changed').open")

    _a_terminal_writes("second")
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.wait_for_selector("#corpus-changed[open]", timeout=_WAIT_MS)


def test_reload_draws_the_page_at_the_new_revision(page: playwright.Page) -> None:
    _a_terminal_writes("third")
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.wait_for_selector("#corpus-changed[open]", timeout=_WAIT_MS)
    current = page.evaluate("fetch('/revision').then(r => r.json())")["revision"]

    with page.expect_navigation(timeout=_WAIT_MS):
        page.click("#corpus-changed button[data-reload]")

    assert page.get_attribute("#corpus-changed", "data-revision") == current
    assert not page.evaluate("document.getElementById('corpus-changed').open")


def test_an_index_started_here_reports_its_outcome(page: playwright.Page) -> None:
    page.goto(page.url.split("?")[0] + "index")

    page.click("main form[action='/index'] button[type=submit]")

    page.wait_for_selector(f"text={JOB_KINDS['index']}", timeout=_WAIT_MS)
    page.wait_for_selector("#job .job[data-state='done']", timeout=_WAIT_MS)


def _wait_for_htmx(page: playwright.Page, selector: str) -> None:
    """Until htmx has processed a swapped-in element, so its triggers are
    listening. The element existing is not enough: a field filled in the
    gap sent nothing, and a test that ran after another failed for it.
    A form submitted in the gap is posted by the browser itself, and the
    window navigates to the answer's page (2026-10-17): every submit in a
    dialog waits for its form first."""
    page.wait_for_function(
        "selector => { const element = document.querySelector(selector);"
        " return Boolean(element && element['htmx-internal-data']); }",
        arg=selector,
        timeout=_WAIT_MS,
    )


def _wait_for_focus_to_settle(page: playwright.Page, form: str) -> None:
    """Until htmx has settled the swap that drew `form`, which is when it
    focuses the swap's `[autofocus]` field: some 20 ms after the field
    exists, so a second field filled in that gap had its text typed into
    the first. The note's group arrived as part of its text, filed with no
    group, and the new group's row never appeared (#522). One settle task
    processes the swapped element and then focuses, synchronously, so the
    form carrying htmx's data means the focus has already moved. `form`
    must match only the new form, never the one it replaced."""
    _wait_for_htmx(page, form)


def _open_branch(page: playwright.Page, collection: str) -> None:
    # Opened by its `<details>`, not by a click: the row's name is a link.
    page.evaluate(
        f"document.querySelector('.tree li[data-collection={collection}] > details')"
        ".open = true"
    )
    page.wait_for_selector(f"#pane-branch-{collection}", timeout=_WAIT_MS)


def test_an_add_here_redraws_the_open_branch_and_is_not_news(
    corpus: Path, page: playwright.Page, tmp_path: Path
) -> None:
    """Brian added papers into `alma` and `alma/special` with the folder
    open: the pane kept what it held when opened, and the next focus said
    the corpus had changed elsewhere. The job's outcome carried its commit
    in a header that `progress.js` fetched and never read."""
    chosen = tmp_path / "elsewhere" / "rivers.md"
    chosen.parent.mkdir()
    chosen.write_text("# Rivers\n\nRivers carry sediment.\n", encoding="utf-8")
    _open_branch(page, "notes")
    drawn_at = page.evaluate("fetch('/revision').then(r => r.json())")

    page.click("a.action[href='/add']")
    page.wait_for_selector("#dialog .add-tab", timeout=_WAIT_MS)
    page.click("#dialog a.tab[href*='kind=file']")
    page.wait_for_selector(
        '#dialog .field[data-uploads="both"] input[name=upload][multiple]',
        timeout=_WAIT_MS,
    )
    page.set_input_files("#dialog input[name=upload][multiple]", str(chosen))
    page.click("#dialog .choices label:has(input[value=notes])")
    page.fill("#dialog input[name=group]", "earth / rivers ")
    _wait_for_htmx(page, "#dialog form")
    page.click("#dialog form[action='/add'] button[type=submit]")

    page.wait_for_selector(
        "#pane-branch-notes li[data-group='earth/rivers']", timeout=_WAIT_MS
    )
    committed = page.evaluate("fetch('/revision').then(r => r.json())")
    assert committed != drawn_at, "the add should have committed"
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.wait_for_timeout(500)
    assert not page.evaluate("document.getElementById('corpus-changed').open")


def test_a_finished_job_redraws_every_part_it_names(
    page: playwright.Page, tmp_path: Path
) -> None:
    """The window added 17 pages and the pane still said "docs 0": the
    outcome named eight parts, and htmx queued every redraw on `<body>`,
    sending the first and the last (#539). The count is the second part,
    and nothing else redraws it; the branch test above watches the last."""
    chosen = tmp_path / "elsewhere" / "rivers.md"
    chosen.parent.mkdir()
    chosen.write_text("# Rivers\n\nRivers carry sediment.\n", encoding="utf-8")
    before = page.inner_text("#pane-documents")

    page.click("a.action[href='/add']")
    page.wait_for_selector("#dialog .add-tab", timeout=_WAIT_MS)
    page.click("#dialog a.tab[href*='kind=file']")
    page.wait_for_selector(
        '#dialog .field[data-uploads="both"] input[name=upload][multiple]',
        timeout=_WAIT_MS,
    )
    page.set_input_files("#dialog input[name=upload][multiple]", str(chosen))
    page.click("#dialog .choices label:has(input[value=notes])")
    _wait_for_htmx(page, "#dialog form")
    page.click("#dialog form[action='/add'] button[type=submit]")
    page.wait_for_selector(".strip .job[data-state='done']", timeout=_WAIT_MS)

    page.wait_for_function(
        "before => document.getElementById('pane-documents').innerText !== before",
        arg=before,
        timeout=_WAIT_MS,
    )


def test_a_folder_of_more_than_a_thousand_files_is_added_whole(
    corpus: Path, page: playwright.Page, tmp_path: Path
) -> None:
    """Brian's Obsidian vault by the folder button, 2594 files (#11): the
    form was refused past 1000 files, and the window said nothing. As the
    browser sends it, each file named by its path inside the folder."""
    count = 1100
    folder = tmp_path / "vault"
    for index in range(count):
        note = folder / f"day{index % 25}" / f"note{index}.md"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(f"# Note {index}\n", encoding="utf-8")

    page.click("a.action[href='/add']")
    page.wait_for_selector("#dialog .add-tab", timeout=_WAIT_MS)
    page.click("#dialog a.tab[href*='kind=file']")
    page.wait_for_selector(
        '#dialog .field[data-uploads="both"] .uploads[data-enhanced]',
        timeout=_WAIT_MS,
    )
    page.set_input_files("#dialog input[name=upload][webkitdirectory]", str(folder))
    page.click("#dialog .choices label:has(input[value=notes])")
    _wait_for_htmx(page, "#dialog form")
    page.click("#dialog form[action='/add'] button[type=submit]")
    page.wait_for_selector(".strip .job[data-state='done']", timeout=120_000)

    held = corpus / "corpus" / "notes"
    assert sum(1 for _ in held.rglob("note*.md")) == count


def test_a_running_add_counts_its_files_in_the_strip(
    page: playwright.Page, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Brian, after the vault went in (#11): "there is no indicator as to how
    many files are being added or where it is". Each file is slowed here so
    the running task can be read."""
    from kennis.engine.corpus import add

    def slowly[**Parameters, Result](
        function: Callable[Parameters, Result],
    ) -> Callable[Parameters, Result]:
        def waited(*arguments: Parameters.args, **options: Parameters.kwargs) -> Result:
            time.sleep(0.2)
            return function(*arguments, **options)

        return waited

    monkeypatch.setattr(add, "_add_one", slowly(add._add_one))
    folder = tmp_path / "vault"
    for index in range(20):
        note = folder / f"note{index}.md"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(f"# Note {index}\n", encoding="utf-8")
    page.click("a.action[href='/add']")
    page.wait_for_selector("#dialog .add-tab", timeout=_WAIT_MS)
    page.click("#dialog a.tab[href*='kind=file']")
    page.wait_for_selector(
        '#dialog .field[data-uploads="both"] .uploads[data-enhanced]',
        timeout=_WAIT_MS,
    )
    page.set_input_files("#dialog input[name=upload][webkitdirectory]", str(folder))
    page.click("#dialog .choices label:has(input[value=notes])")
    _wait_for_htmx(page, "#dialog form")
    page.click("#dialog form[action='/add'] button[type=submit]")

    count = ".strip .job-segment .job-count"
    page.wait_for_function(
        "selector => /^[1-9][0-9]* of 20$/.test("
        "document.querySelector(selector)?.textContent || '')",
        arg=count,
        timeout=_WAIT_MS,
    )
    step = page.inner_text(".strip .job-segment .job-step")
    assert step.startswith("Adding vault/note"), step


def test_the_files_being_sent_are_counted_in_the_dialog(
    page: playwright.Page, tmp_path: Path
) -> None:
    """No task exists until the last byte has arrived, and the dialog's
    spinner said nothing for however long that took (#11). Chromium's own
    throttle makes the sending last long enough to be seen."""
    folder = tmp_path / "vault"
    for index in range(40):
        note = folder / f"note{index}.md"
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(f"# Note {index}\n" + "word " * 5000, encoding="utf-8")
    page.click("a.action[href='/add']")
    page.wait_for_selector("#dialog .add-tab", timeout=_WAIT_MS)
    page.click("#dialog a.tab[href*='kind=file']")
    page.wait_for_selector(
        '#dialog .field[data-uploads="both"] .uploads[data-enhanced]',
        timeout=_WAIT_MS,
    )
    page.set_input_files("#dialog input[name=upload][webkitdirectory]", str(folder))
    page.click("#dialog .choices label:has(input[value=notes])")
    _wait_for_htmx(page, "#dialog form")
    throttle = page.context.new_cdp_session(page)
    throttle.send("Network.enable")
    throttle.send(
        "Network.emulateNetworkConditions",
        {
            "offline": False,
            "latency": 0,
            "downloadThroughput": -1,
            "uploadThroughput": 256 * 1024,
        },
    )
    page.click("#dialog form[action='/add'] button[type=submit]")

    sending = "#dialog .form-foot .sending"
    page.wait_for_selector(f"{sending}:not([hidden])", timeout=_WAIT_MS)
    said = page.inner_text(sending)
    prefix = words.UPLOAD_SENDING.split("{")[0]
    assert said.startswith(prefix), said
    assert page.is_hidden("#dialog .form-foot .destination")
    page.wait_for_selector(".strip .job[data-state='done']", timeout=60_000)


def test_a_note_in_a_new_group_appears_in_the_open_branch(
    page: playwright.Page,
) -> None:
    _open_branch(page, "notes")
    page.click("a[href='/remember']")
    page.wait_for_selector("#dialog textarea[name=text]", timeout=_WAIT_MS)
    _wait_for_focus_to_settle(page, "#dialog form")
    page.fill("#dialog textarea[name=text]", "Rivers carry sediment.")
    page.fill("#dialog input[name=group]", "earth / rivers ")

    _wait_for_htmx(page, "#dialog form")
    page.click("#dialog button[type=submit]")

    page.wait_for_selector(
        "#pane-branch-notes li[data-group='earth/rivers']", timeout=_WAIT_MS
    )


def test_the_status_bar_is_one_slim_line(page: playwright.Page) -> None:
    """Brian, 2026-10-16: the strip took a third of the window. Option A
    keeps it one slim line whatever a job says."""
    page.set_viewport_size({"width": 1280, "height": 800})
    page.reload()

    height = page.evaluate("document.querySelector('.strip').offsetHeight")

    assert height <= 34, height


def _index_from_the_bar(corpus: Path, page: playwright.Page) -> None:
    source = corpus / "sources" / "rivers.md"
    source.write_text("# Rivers\n\nRivers carry sediment.\n", encoding="utf-8")
    assert CliRunner().invoke(main, ["corpus", "add", "-n", str(source)]).exit_code == 0
    page.set_viewport_size({"width": 1280, "height": 800})
    page.reload()
    page.click("#strip-status [data-status='waiting'] button[type=submit]")
    page.wait_for_selector(".strip .job[data-state='done']", timeout=_WAIT_MS)


def test_a_finished_job_is_its_segment_and_its_panel_opens_above_it(
    corpus: Path, page: playwright.Page
) -> None:
    """Finished, the strip kept "2093 of 2093", said the headline on a line
    of its own and the status under it. Now the segment says the headline
    in the state the outcome reports, the bar stays one line, and the
    panel opens above the bar on a click and closes on Escape."""
    _index_from_the_bar(corpus, page)

    headline = page.inner_text(".strip .job-panel .job-step")
    assert page.inner_text(".strip .job-segment .job-step") == headline
    assert page.is_hidden(".strip .job-panel"), "a job that went well stays closed"
    shown = page.evaluate(
        "[...document.querySelectorAll('.strip .job-segment .job-state > *')]"
        ".filter(icon => getComputedStyle(icon).display !== 'none').length"
    )
    assert shown == 1, "one state icon at a time"
    assert page.is_hidden(".strip [data-status='change']"), "the job takes its place"
    assert page.evaluate("document.querySelector('.strip').offsetHeight") <= 34

    page.click(".strip .job-segment")
    page.wait_for_selector(".strip .job-panel:popover-open", timeout=_WAIT_MS)
    panel, bar = page.evaluate(
        "[document.querySelector('.strip .job-panel').getBoundingClientRect().bottom,"
        " document.querySelector('.strip').getBoundingClientRect().top]"
    )
    assert panel <= bar, (panel, bar)
    assert page.inner_text(".strip .job-panel .job-count") == ""

    page.keyboard.press("Escape")
    page.wait_for_selector(".strip .job-panel", state="hidden", timeout=_WAIT_MS)


def test_a_job_that_asks_something_opens_its_panel_itself(
    corpus: Path, page: playwright.Page
) -> None:
    """A refusal or a choice is shown, not left behind a click. An add of
    a file that is not there ends with something for the reader to read."""
    page.set_viewport_size({"width": 1280, "height": 800})
    page.evaluate(
        "htmx.ajax('POST', '/add', {target: '#job', swap: 'innerHTML',"
        " values: {identifiers: '/nowhere/at/all.md',"
        " collection: 'notes'}})"
    )
    page.wait_for_selector(
        ".strip .job:is([data-state='failed'], [data-state='attention'])",
        timeout=_WAIT_MS,
    )

    page.wait_for_selector(".strip .job-panel:popover-open", timeout=_WAIT_MS)


def test_a_pack_file_that_is_not_there_keeps_the_dialog_and_says_so_in_it(
    page: playwright.Page,
) -> None:
    """It closed the dialog and put a bold sentence beside the bar's job
    (Brian, 2026-10-16). What was typed is corrected where it was typed."""
    page.click("a.action[href='/pack']")
    page.wait_for_selector("#dialog input[name=path]", timeout=_WAIT_MS)
    page.fill("#dialog input[name=path]", "/nowhere/pack.ken.yml")

    _wait_for_htmx(page, "#dialog form")
    page.click("#dialog button[type=submit]")

    page.wait_for_selector("#pack-problem p", timeout=_WAIT_MS)
    assert page.is_visible("#dialog input[name=path]")
    assert page.input_value("#dialog input[name=path]") == "/nowhere/pack.ken.yml"
    weight = page.evaluate(
        "getComputedStyle(document.querySelector('#pack-problem p')).fontWeight"
    )
    assert weight == "400", weight
    assert page.inner_text("#job") == ""


def test_a_pack_file_is_chosen_from_the_chooser(
    corpus: Path, page: playwright.Page
) -> None:
    pack = corpus / "sources" / "alpha.ken.yml"
    pack.write_text("id: alpha\n", encoding="utf-8")
    page.click("a.action[href='/pack']")
    page.wait_for_selector("#dialog input[name=path]", timeout=_WAIT_MS)
    page.click("#dialog .browse")
    page.wait_for_selector("#dialog .chooser-panel", timeout=_WAIT_MS)
    # Opened at the folder holding the pack, as a click on folders would.
    page.evaluate(
        "folder => htmx.ajax('GET', '/browse?target=path&path=' +"
        " encodeURIComponent(folder), {target: '#dialog .chooser', swap: 'innerHTML'})",
        str(pack.parent),
    )
    page.wait_for_selector(f"#dialog [data-choose='{pack}']", timeout=_WAIT_MS)

    page.click(f"#dialog [data-choose='{pack}']")

    assert page.input_value("#dialog input[name=path]") == str(pack)


def test_a_task_that_could_not_begin_opens_its_panel(page: playwright.Page) -> None:
    page.evaluate(
        "htmx.ajax('POST', '/index', {target: '#job', swap: 'innerHTML',"
        " values: {collection: 'notse'}})"
    )

    page.wait_for_selector(".strip .job[data-state='failed']", timeout=_WAIT_MS)
    page.wait_for_selector(".strip .job-panel:popover-open", timeout=_WAIT_MS)


def test_the_browser_draws_its_own_parts_in_the_theme(page: playwright.Page) -> None:
    """A select's list, the search field's cross and a number field's
    arrows were light in the dark theme: no `color-scheme` (#476)."""
    page.emulate_media(color_scheme="dark")
    page.reload()

    scheme = page.evaluate("getComputedStyle(document.documentElement).colorScheme")
    select = page.evaluate(
        "getComputedStyle(document.querySelector('select[name=scope]')).appearance"
    )

    assert scheme == "dark"
    assert select == "base-select"


def test_a_running_job_s_bar_is_drawn_by_the_theme(
    app_page_with_last_job: playwright.Page,
) -> None:
    page = app_page_with_last_job
    drawn = page.evaluate(
        "[...document.querySelectorAll('progress')]"
        ".map(bar => getComputedStyle(bar).appearance)"
    )

    assert drawn and set(drawn) == {"none"}


def test_a_segmented_control_is_no_wider_than_its_buttons(
    page: playwright.Page,
) -> None:
    page.click("a.action[href='/index']")
    page.wait_for_selector("#dialog .segmented", timeout=_WAIT_MS)

    widths = page.evaluate(
        "(() => { const control = document.querySelector('#dialog .segmented');"
        " const buttons = [...control.children].reduce("
        "(sum, child) => sum + child.getBoundingClientRect().width, 0);"
        " return [control.getBoundingClientRect().width, buttons]; })()"
    )

    assert widths[0] <= widths[1] + 4, widths


def test_no_link_in_the_status_bar_is_underlined(
    app_page_with_last_job: playwright.Page,
) -> None:
    page = app_page_with_last_job
    page.click(".strip .job-segment")
    page.wait_for_selector(".strip .job-panel:popover-open", timeout=_WAIT_MS)
    underlined = page.evaluate(
        "[...document.querySelectorAll('.strip a')]"
        ".filter(a => getComputedStyle(a).textDecorationLine.includes('underline'))"
        ".map(a => a.outerHTML)"
    )

    assert page.locator(".strip a").count() >= 3
    assert underlined == []


@pytest.fixture
def app_page_with_last_job(page: playwright.Page) -> playwright.Page:
    """A page whose strip shows the last job: an index started and ended
    from the window, then a fresh page, which the server draws it on."""
    page.goto(page.url.split("?")[0] + "index")
    page.click("form[action='/index']:not(.index) button[type=submit]")
    page.wait_for_selector(".strip .job[data-state='done']", timeout=_WAIT_MS)
    page.goto(page.url.split("?")[0])
    page.wait_for_selector(".strip .job-panel a[href^='/job/']", state="attached")
    return page


def test_at_phone_width_the_status_bar_does_not_scroll(
    app_page_with_last_job: playwright.Page,
) -> None:
    page = app_page_with_last_job
    page.set_viewport_size({"width": 400, "height": 800})
    page.reload()

    widths = page.evaluate(
        "[document.querySelector('.strip').scrollWidth,"
        " document.querySelector('.strip').clientWidth,"
        " document.documentElement.scrollWidth, window.innerWidth]"
    )

    assert widths[0] <= widths[1], widths
    assert widths[2] <= widths[3], widths


def test_an_index_starts_without_a_script(address: str) -> None:
    """The window works without a script (11a). Six forms had only
    `hx-post`, so here the button submitted a GET to the page it was on;
    and with that fixed, the origin check refused the POST, because under
    `no-referrer` a plain form's origin is sent as `null`."""
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=os.environ.get("KENNIS_TEST_CHROMIUM") or None
        )
        tab = browser.new_context(java_script_enabled=False).new_page()
        tab.goto(address)
        tab.goto(address.split("?")[0] + "index")

        tab.click("main form[action='/index'] button[type=submit]")

        assert "/job/" in tab.url
        browser.close()


def test_the_pane_closes_and_stays_closed(page: playwright.Page) -> None:
    page.click("#pane-toggle")
    page.reload()

    assert page.evaluate("document.documentElement.dataset.pane") == "closed"


def test_at_phone_width_the_bar_keeps_its_names_and_the_pane_is_a_drawer(
    page: playwright.Page,
) -> None:
    """Below 46rem every action's name was `display: none` - a link with
    no name - and the pane and its toggle were removed outright, taking
    the tree with them. At 400% zoom a laptop is this narrow too."""
    page.set_viewport_size({"width": 390, "height": 844})
    page.reload()

    shown = page.evaluate(
        "[...document.querySelectorAll('.action .label')]"
        ".map(label => getComputedStyle(label).display)"
    )
    assert shown and "none" not in shown
    assert page.is_hidden(".pane")

    page.click("#pane-toggle")
    page.wait_for_selector(".pane", state="visible", timeout=_WAIT_MS)
    page.keyboard.press("Escape")
    page.wait_for_selector(".pane", state="hidden", timeout=_WAIT_MS)


def test_a_row_menu_stays_in_the_window_and_closes_when_focus_leaves(
    page: playwright.Page,
) -> None:
    """Clipped by the pane's edge ("pen", "ove to group"), and left open
    over whatever the keyboard moved on to."""
    # Opened by its property: a click on the row lands on the name,
    # which is a link to the collection's page.
    page.evaluate(
        "document.querySelector('.tree li[data-collection=notes] > details')"
        ".open = true"
    )
    page.wait_for_selector("li.row details.menu summary", timeout=_WAIT_MS)
    page.click("li.row details.menu summary")
    page.wait_for_selector("li.row details.menu[open] .menu-items", timeout=_WAIT_MS)

    left = page.evaluate(
        "document.querySelector('details.menu[open] .menu-items')"
        ".getBoundingClientRect().left"
    )
    assert left >= 0

    page.focus("input[name=q]")
    assert page.query_selector("details.menu[open]") is None


def test_the_search_key_is_not_typed_into_the_empty_box(page: playwright.Page) -> None:
    """The box is focused on arrival, so `/` - the key drawn in it for
    "go to the search" - became the first character of the query."""
    page.focus("input[name=q]")
    page.keyboard.press("/")
    page.keyboard.type("gain")

    assert page.input_value("input[name=q]") == "gain"


def test_a_refused_add_keeps_the_dialog_and_what_was_typed(
    page: playwright.Page,
) -> None:
    """The dialog closed on every submit, so a refusal arrived in the
    strip and everything typed into the form was gone."""
    page.goto(page.url.split("?")[0])
    page.click("a.action[href='/add']")
    page.wait_for_selector("#dialog .add-tab", timeout=_WAIT_MS)
    page.click("#dialog a.tab[href*='kind=group']")
    page.wait_for_selector("#dialog textarea[name=lines-1]", timeout=_WAIT_MS)
    _wait_for_focus_to_settle(page, "#dialog form:has(textarea[name=lines-1])")
    page.fill("#dialog input[name=group-1]", "instruments")
    page.fill("#dialog textarea[name=lines-1]", "a-note.md")

    _wait_for_htmx(page, "#dialog form")
    page.click("#dialog form[action='/add'] button[type=submit]")
    page.wait_for_selector("#add-problem p", timeout=_WAIT_MS)

    assert page.is_visible("#dialog dialog[open], #dialog dialog")
    assert words.CHOOSE_A_COLLECTION in page.inner_text("#add-problem")
    assert page.input_value("#dialog textarea[name=lines-1]") == "a-note.md"


def test_the_palette_finds_a_document_only_once_something_is_typed(
    page: playwright.Page,
) -> None:
    page.keyboard.press("Control+k")
    page.wait_for_selector("#dialog .palette-input", timeout=_WAIT_MS)
    assert page.is_hidden("#dialog [data-typed]")

    page.fill("#dialog .palette-input", "calibration")

    page.wait_for_selector("#dialog [data-typed]:not([hidden])", timeout=_WAIT_MS)
    shown = page.inner_text("#dialog [data-typed]:not([hidden])")
    assert "calibration" in shown.casefold()


def test_the_palette_opens_on_its_shortcut(page: playwright.Page) -> None:
    page.keyboard.press("Control+k")

    page.wait_for_selector("#dialog input", timeout=_WAIT_MS)


# Written by hand: every page a person can reach from the bar, the pane and
# the palette. The `page` fixture fails a test on any console error.
PAGES = [
    "",
    "corpus",
    "collection/notes",
    "settings",
    "activity",
    "add",
    "add?kind=paper",
    "add?kind=site",
    "remember",
    "index",
    "sync",
    "pack",
    "palette",
    "?q=antenna",
]


@pytest.mark.parametrize("path", PAGES)
def test_every_page_opens_without_an_error(page: playwright.Page, path: str) -> None:
    answer = page.goto(page.url.split("?")[0] + path)

    assert answer is not None and answer.status == 200
    assert page.evaluate("document.styleSheets.length") >= 1


# The browser's own link colours, unvisited and visited.
_BROWSER_BLUES = ("rgb(0, 0, 238)", "rgb(85, 26, 139)")


def test_no_link_wears_the_browser_s_own_colour(page: playwright.Page) -> None:
    """The strip's "Last:" link and Activity's job links were the
    browser's blue, about 1.6:1 on the dark strip. A stylesheet test
    cannot see that: the colour was nobody's in the palette. Both links
    exist only once something has run, so an index runs first."""
    root = page.url.split("?")[0]
    page.goto(root + "index")
    page.click("main form[action='/index'] button[type=submit]")
    page.wait_for_selector("#job .job[data-state='done']", timeout=_WAIT_MS)

    seen: set[str] = set()
    for path in PAGES:
        page.goto(root + path)
        seen |= set(
            page.evaluate(
                "[...document.querySelectorAll('a')]"
                ".map(a => getComputedStyle(a).color)"
            )
        )

    assert not seen & set(_BROWSER_BLUES)


def test_an_inline_script_does_not_run(address: str) -> None:
    """What a converted page that escaped the renderer could add: the
    browser refuses it under the window's content policy."""
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=os.environ.get("KENNIS_TEST_CHROMIUM") or None
        )
        tab = browser.new_page()
        tab.goto(address)

        ran = tab.evaluate(
            """() => {
                const script = document.createElement("script");
                script.textContent = "window.injected = true";
                document.body.appendChild(script);
                return window.injected === true;
            }"""
        )

        assert ran is False
        browser.close()


def test_a_file_chosen_in_the_browsers_picker_is_added(
    page: playwright.Page, corpus: Path, tmp_path: Path
) -> None:
    """The browser's own picker, through the form: the native dialog of the
    computer the reader sits at, which is the one that works when kennis
    runs elsewhere behind `ssh -L`. Recorded as uploaded, not as the
    temporary path it was read from."""
    chosen = tmp_path / "elsewhere" / "beam-model.md"
    chosen.parent.mkdir()
    chosen.write_text("# Beam model\n\nThe primary beam.\n", encoding="utf-8")
    page.goto(page.url.split("?")[0])
    page.click("a.action[href='/add']")
    page.wait_for_selector("#dialog .add-tab", timeout=_WAIT_MS)
    page.click("#dialog a.tab[href*='kind=file']")
    # The Files tab's own picker: the Paper tab, open first, has one too,
    # and a wait that matched it could act on a tab about to be replaced.
    page.wait_for_selector(
        '#dialog .field[data-uploads="both"] input[name=upload][multiple]',
        timeout=_WAIT_MS,
    )

    page.set_input_files("#dialog input[name=upload][multiple]", str(chosen))
    page.click("#dialog .choices label:has(input[value=notes])")
    _wait_for_htmx(page, "#dialog form")
    page.click("#dialog form[action='/add'] button[type=submit]")

    added: list[Path] = []
    for _ in range(100):
        added = [
            path
            for path in (corpus / "corpus" / "notes").rglob("*.md")
            if "Beam model" in path.read_text(encoding="utf-8")
        ]
        if added:
            break
        page.wait_for_timeout(100)
    [document] = added
    frontmatter, _ = split_frontmatter(document.read_text(encoding="utf-8"))
    source = frontmatter["source"]
    assert isinstance(source, dict)
    assert source["from"] == "upload:beam-model.md"


def test_what_was_chosen_in_the_picker_is_said_back_and_can_be_cleared(
    page: playwright.Page, tmp_path: Path
) -> None:
    """The bare inputs said "Choose File" on both and "No file chosen"
    beside them; the picker now names what it will send."""
    chosen = []
    for name in ("a.md", "b.md", "c.md", "d.md"):
        path = tmp_path / name
        path.write_text(f"# {name}\n", encoding="utf-8")
        chosen.append(str(path))
    folder = tmp_path / "papers"
    (folder / "deep").mkdir(parents=True)
    (folder / "one.md").write_text("# One\n", encoding="utf-8")
    (folder / "deep" / "two.md").write_text("# Two\n", encoding="utf-8")
    page.goto(page.url.split("?")[0])
    page.click("a.action[href='/add']")
    page.wait_for_selector("#dialog .add-tab", timeout=_WAIT_MS)
    page.click("#dialog a.tab[href*='kind=file']")
    page.wait_for_selector(
        '#dialog .field[data-uploads="both"] .uploads[data-enhanced]',
        timeout=_WAIT_MS,
    )
    said = "#dialog .upload-said"

    assert page.inner_text(said) == words.UPLOAD_SAID["none"]
    # Hidden from sight, not from the form or the keyboard.
    assert (
        page.eval_on_selector(
            "#dialog input[name=upload][multiple]", "e => getComputedStyle(e).opacity"
        )
        == "0"
    )

    page.set_input_files("#dialog input[name=upload][multiple]", chosen)
    assert page.inner_text(said) == "4 files: a.md, b.md, c.md and 1 more"

    page.click("#dialog [data-upload-clear]")
    assert page.inner_text(said) == words.UPLOAD_SAID["none"]

    page.set_input_files("#dialog input[name=upload][webkitdirectory]", str(folder))
    assert page.inner_text(said) == "The folder papers, 2 files"


def test_project_shows_on_the_files_tab_only_for_docs(page: playwright.Page) -> None:
    """It names a docs page's directory and nothing else, and was offered
    for every collection."""
    page.goto(page.url.split("?")[0])
    page.click("a.action[href='/add']")
    page.wait_for_selector("#dialog .add-tab", timeout=_WAIT_MS)
    page.click("#dialog a.tab[href*='kind=file']")
    page.wait_for_selector("#dialog .field[data-name=collection]", timeout=_WAIT_MS)
    project = "#dialog .field[data-name=project]"

    assert page.is_hidden(project)
    page.click("#dialog .choices label:has(input[value=notes])")
    assert page.is_hidden(project)
    page.click("#dialog .choices label:has(input[value=docs])")
    assert page.is_visible(project)


def test_the_paper_tab_shows_only_the_way_in_chosen(page: playwright.Page) -> None:
    """The identifier field up front, and a PDF's picker and identifier
    only once PDF is chosen - an arXiv ID was typed into both."""
    page.goto(page.url.split("?")[0])
    page.click("a.action[href='/add']")
    page.wait_for_selector("#dialog .ways", timeout=_WAIT_MS)
    typed = "#dialog .field[data-name=identifiers]"
    pdf = "#dialog .field[data-name=pdf]"
    which = "#dialog .field[data-name=identifier]"

    assert page.is_visible(typed)
    assert page.is_hidden(pdf) and page.is_hidden(which)
    page.click("#dialog .choices label:has(input[value=pdf])")
    assert page.is_hidden(typed)
    assert page.is_visible(pdf) and page.is_visible(which)


def test_the_paper_preview_fills_the_fields_and_an_edit_unmarks_one(
    page: playwright.Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Out of band, so htmx must process the redraw it did not target;
    and the mark follows the reader's edit, which only a browser runs."""
    from kennis.engine.literature.metadata import PaperMetadata

    monkeypatch.setattr(
        "kennis.engine.corpus.preview.lookup_arxiv_metadata",
        lambda arxiv_id, *, client=None: PaperMetadata(
            title="A Paper About Calibration", authors="Brian Welman", year="2024"
        ),
    )
    page.goto(page.url.split("?")[0])
    page.click("a.action[href='/add']")
    page.wait_for_selector("#dialog .ways", timeout=_WAIT_MS)
    _wait_for_htmx(page, "#dialog input[name=identifiers]")
    page.fill("#dialog input[name=identifiers]", "2409.19750")
    page.wait_for_selector("#dialog input[name=title].prefilled", timeout=_WAIT_MS)

    title = page.locator("#dialog input[name=title]")
    assert title.input_value() == "A Paper About Calibration"
    assert page.locator("#dialog input[name=citekey]").input_value() == (
        "welmanPaperAboutCalibration2024"
    )
    marked = title.evaluate("element => getComputedStyle(element).backgroundColor")

    title.press("End")
    title.type(" II")
    assert "prefilled" not in (title.get_attribute("class") or "")
    # Waited for rather than read once: the field's colours change by a
    # transition, so the first frame after the edit is still the wash.
    page.wait_for_function(
        "([element, marked]) => getComputedStyle(element).backgroundColor !== marked",
        arg=[title.element_handle(), marked],
        timeout=_WAIT_MS,
    )


def test_a_slow_lookup_says_it_is_looking_until_it_answers(
    page: playwright.Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pasted address and an immediate Add closed the dialog before
    arXiv answered, and nothing said a lookup was under way."""
    import time

    from kennis.engine.literature.metadata import PaperMetadata

    def slowly(arxiv_id: str, *, client: object = None) -> PaperMetadata:
        time.sleep(1.5)
        return PaperMetadata(title="Slow Paper", authors="Ada One", year="2024")

    monkeypatch.setattr("kennis.engine.corpus.preview.lookup_arxiv_metadata", slowly)
    page.goto(page.url.split("?")[0])
    page.click("a.action[href='/add']")
    page.wait_for_selector("#dialog .ways", timeout=_WAIT_MS)
    _wait_for_htmx(page, "#dialog input[name=identifiers]")
    page.fill("#dialog input[name=identifiers]", "https://arxiv.org/abs/2409.19750")

    page.wait_for_selector("#add-looking", state="visible", timeout=_WAIT_MS)
    page.wait_for_selector("#dialog .found", timeout=_WAIT_MS)
    # Waited for, not read at once: htmx drops its request class just after
    # the swap, and in a loaded suite the read landed between the two.
    page.wait_for_selector("#add-looking", state="hidden", timeout=_WAIT_MS)


def test_a_sync_that_could_not_fetch_a_paper_asks_for_it_once(
    page: playwright.Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Brian, 2026-10-26: a paper with no open copy is asked for when the
    sync ends - its page, a word about institutional access, the browser's
    own picker - and Cancel skips it. Asked when the job ends in front of
    the reader and not again: the next page draws the outcome in the strip
    and must not open the dialog a second time."""
    import kennis.gui.routes.jobs as job_routes
    from kennis.engine.corpus.sync import CorpusSync
    from kennis.engine.refusals import NoPublisherText

    doi = "10.48479/bhpj-nz95"
    unfetched = CorpusSync(
        actions=(),
        counts={},
        deferred=(),
        copied=(),
        failed=(f"doi:{doi}",),
        why=((f"doi:{doi}", NoPublisherText(kind="doi", value=doi)),),
    )

    def synchronised(context: object, **kwargs: object) -> CorpusSync:
        return unfetched

    monkeypatch.setattr(job_routes, "synchronise_corpus", synchronised)

    page.click("a.action[href='/sync']")
    _wait_for_htmx(page, "#dialog form[action='/sync']")
    page.click("#dialog form[action='/sync'] button[type=submit]")
    asked = "#dialog dialog[open] form[action='/supply']"
    page.wait_for_selector(asked, timeout=_WAIT_MS)
    assert doi in page.inner_text("#dialog dialog[open]")
    assert page.locator("#dialog dialog[open] input[type=file]").count() == 1

    page.click("#dialog dialog[open] a.button[data-close]")
    page.wait_for_selector("#dialog dialog", state="detached", timeout=_WAIT_MS)
    page.reload()
    page.wait_for_selector(".strip .job[data-state]", timeout=_WAIT_MS)
    assert page.locator("#dialog dialog").count() == 0


def _until(condition: object, within: float = _WAIT_MS / 1000) -> bool:
    import time

    assert callable(condition)
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return bool(condition())


def test_two_windows_share_one_held_connection(
    served: tuple[str, FastAPI], page: playwright.Page
) -> None:
    """Browsers allow six HTTP/1.1 connections to a host across all its
    tabs; a stream held by each would leave a seventh request waiting."""
    address, app = served
    presence = app.state.presence
    assert _until(lambda: presence.open_windows() == 1)

    second = page.context.new_page()
    second.goto(address)
    second.wait_for_load_state("load")
    second.wait_for_timeout(500)

    assert presence.open_windows() == 1


def test_a_window_whose_service_stopped_says_so(
    served: tuple[str, FastAPI], page: playwright.Page
) -> None:
    _, app = served
    presence = app.state.presence
    assert _until(lambda: presence.open_windows() == 1)
    dialog = page.locator("#service-gone")
    assert not dialog.evaluate("element => element.open")

    presence.end()

    page.wait_for_function(
        "() => document.getElementById('service-gone').open", timeout=_WAIT_MS
    )
    assert words.SERVICE_GONE_HEADING in dialog.inner_text()
    # Nothing behind it can answer, so nothing may close it.
    page.keyboard.press("Escape")
    assert dialog.evaluate("element => element.open")


def test_a_window_whose_stream_dropped_while_kennis_runs_connects_again(
    served: tuple[str, FastAPI], page: playwright.Page
) -> None:
    """A browser that froze a background tab and woke it: the stream is gone
    and the service is not. Ended here from the server's side without
    marking the service stopped, which nothing but this test does."""
    _, app = served
    presence = app.state.presence
    assert _until(lambda: presence.open_windows() == 1)
    held = list(presence._streams)

    for stream in held:
        stream.loop.call_soon_threadsafe(stream.ended.set)

    assert _until(lambda: presence.open_windows() == 1 and presence._streams != held)
    page.wait_for_timeout(300)
    assert not page.locator("#service-gone").evaluate("element => element.open")


def test_a_passage_shown_by_the_service_opens_in_this_tab(
    served: tuple[str, FastAPI], page: playwright.Page
) -> None:
    """`kennis open` with a window open moves that window rather than
    opening a tab (Brian, 2026-11-01): the page acknowledges, then goes."""
    import threading

    _, app = served
    presence = app.state.presence
    assert _until(lambda: presence.open_windows() == 1)
    answers: list[bool] = []
    asking = threading.Thread(
        target=lambda: answers.append(presence.show("/settings", wait=5))
    )

    asking.start()
    asking.join(10)

    assert answers == [True]
    page.wait_for_url("**/settings", timeout=_WAIT_MS)
    assert len(page.context.pages) == 1


def _a_tagged_note(page: playwright.Page) -> None:
    """The note's first passage tagged, and its page opened."""
    from kennis.engine.corpus.layout import index_root
    from kennis.engine.rag.index import load_index

    (first, *_) = load_index(index_root(existing_corpus().corpus_root), "notes").chunks
    tagged = CliRunner().invoke(
        main,
        ["tag", "calibration", f"id={first.document_id}", f"chunk={first.chunk_index}"],
    )
    assert tagged.exit_code == 0, tagged.output
    page.fill("input[name=q]", "antenna")
    page.wait_for_selector("#hits .hit a.title", timeout=_WAIT_MS)
    page.click("#hits .hit a.title")
    page.wait_for_selector("article .tag-run", timeout=_WAIT_MS)
    page.wait_for_selector(".katex", timeout=_WAIT_MS)


# Every element of the article that is the document's own, by position.
_BOXES = """() => [...document.querySelectorAll('article *')]
  .filter(element => !element.closest('.tag-run-head')
                     && !element.matches('.tag-run'))
  .map(element => {
    const box = element.getBoundingClientRect();
    return [element.tagName, box.left, box.top, box.width, box.height];
  })"""


def test_a_tagged_passage_moves_no_line_of_the_document(page: playwright.Page) -> None:
    """Brian, #50: the tags "affect the text placement and wrapping, which I
    feel they should not". Every box in the article, with the runs drawn,
    against the same page with the runs taken out."""
    _a_tagged_note(page)

    drawn = page.evaluate(_BOXES)
    page.evaluate(
        """() => document.querySelectorAll('.tag-run').forEach(run => {
             run.querySelector('.tag-run-head').remove();
             run.replaceWith(...run.childNodes);
           })"""
    )
    unwrapped = page.evaluate(_BOXES)

    assert len(drawn) > 3
    assert drawn == unwrapped


def test_a_passage_s_tags_show_only_while_its_marker_is_pointed_at_or_focused(
    page: playwright.Page,
) -> None:
    _a_tagged_note(page)
    chips = page.locator("article .tag-run-chips")

    assert not chips.is_visible()
    page.focus("article .tag-run-marker")
    assert chips.is_visible()
    assert chips.inner_text().strip() == "calibration"
    page.evaluate("document.activeElement.blur()")
    assert not chips.is_visible()
    page.hover("article .tag-run-marker")
    assert chips.is_visible()


# ---------------------------------------------------------------------------
# The settings page: chips for an ordered setting, and the save bar (#670)
# ---------------------------------------------------------------------------

_ORDER_KEY = "retrieval.default_collections"


def _open_settings(page: playwright.Page, address: str, tab: str) -> None:
    page.goto(f"{address.split('/?')[0]}/settings?tab={tab}")
    page.wait_for_selector(".save-bar button", timeout=_WAIT_MS)


def _chips(page: playwright.Page) -> list[str]:
    return list(
        page.eval_on_selector_all(
            ".order-chip", "chips => chips.map(chip => chip.dataset.value)"
        )
    )


def _order_field(page: playwright.Page) -> str:
    return str(
        page.eval_on_selector(f'input[name="{_ORDER_KEY}"]', "field => field.value")
    )


def test_an_ordered_setting_is_drawn_as_chips_in_place_of_its_field(
    page: playwright.Page, address: str
) -> None:
    _open_settings(page, address, "searching")

    assert page.locator(".order-chips").is_visible()
    assert not page.locator(f'input[name="{_ORDER_KEY}"]').is_visible()
    assert page.locator(".order-hint").is_visible()
    assert _chips(page) == ["context", "literature", "docs", "notes", "annotations"]
    # Five chips on one line or two, each a box of some size: the layout's
    # field rule did not stretch a tick box across the row.
    tops: list[int] = []
    for chip in page.locator(".order-chip").all():
        box = chip.bounding_box()
        assert box is not None and 60 < box["width"] < 260, box
        tops.append(round(box["y"]))
    # Side by side, at least two to a line: in the narrow column beside the
    # name they stacked one to a line and read as a list of rows. Five
    # chips take three lines at this width.
    lines = len(set(tops))
    assert lines <= (len(tops) + 1) // 2 and tops.count(tops[0]) >= 2, tops
    tab_tops: set[int] = set()
    for tab in page.locator(".settings-tab").all():
        box = tab.bounding_box()
        assert box is not None
        tab_tops.add(round(box["y"]))
    assert len(tab_tops) == 1, "the five tabs wrapped onto a second line"


def test_a_chip_s_button_moves_it_and_the_field_follows(
    page: playwright.Page, address: str
) -> None:
    _open_settings(page, address, "searching")

    page.click('.order-chip[data-value="context"] [data-move="later"]')

    assert _chips(page) == ["literature", "context", "docs", "notes", "annotations"]
    assert _order_field(page) == "literature context docs notes annotations"
    # The keyboard's place is kept, so the chip can be moved again.
    assert (
        page.evaluate("document.activeElement.closest('.order-chip').dataset.value")
        == "context"
    )
    page.keyboard.press("Enter")
    assert _chips(page) == ["literature", "docs", "context", "notes", "annotations"]


def test_a_chip_is_moved_earlier_again_and_again_from_the_keyboard(
    page: playwright.Page, address: str
) -> None:
    """The button pressed keeps the focus, so Enter moves the chip once
    more. Moving the chip itself, not its neighbour, took the focus away
    after one step in this direction."""
    _open_settings(page, address, "searching")

    page.focus('.order-chip[data-value="notes"] [data-move="earlier"]')
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")

    assert _chips(page) == ["notes", "context", "literature", "docs", "annotations"]
    assert _order_field(page) == "notes context literature docs annotations"


def test_a_chip_at_the_end_does_not_move_past_it(
    page: playwright.Page, address: str
) -> None:
    _open_settings(page, address, "searching")

    page.click('.order-chip[data-value="annotations"] [data-move="later"]')
    page.click('.order-chip[data-value="context"] [data-move="earlier"]')

    assert _chips(page) == ["context", "literature", "docs", "notes", "annotations"]


def test_unticking_a_chip_leaves_it_out_of_the_field(
    page: playwright.Page, address: str
) -> None:
    _open_settings(page, address, "searching")

    page.uncheck('.order-chip[data-value="docs"] input[type=checkbox]')

    assert _order_field(page) == "context literature notes annotations"
    assert page.locator('.order-chip[data-value="docs"][data-left-out]').count() == 1
    page.check('.order-chip[data-value="docs"] input[type=checkbox]')
    assert _order_field(page) == "context literature docs notes annotations"


def test_a_chip_is_dragged_to_another_place(
    page: playwright.Page, address: str
) -> None:
    _open_settings(page, address, "searching")

    page.drag_and_drop(
        '.order-chip[data-value="notes"] .grip',
        '.order-chip[data-value="context"]',
        target_position={"x": 3, "y": 6},
    )

    assert _chips(page) == ["notes", "context", "literature", "docs", "annotations"]
    assert _order_field(page) == "notes context literature docs annotations"


def test_saving_the_chips_writes_the_setting_and_draws_the_chips_again(
    page: playwright.Page, address: str
) -> None:
    from kennis.engine.settings import load_settings

    _open_settings(page, address, "searching")
    page.click('.order-chip[data-value="notes"] [data-move="earlier"]')
    page.uncheck('.order-chip[data-value="context"] input[type=checkbox]')

    page.click(".save-bar button[type=submit]")
    page.wait_for_selector(".save-bar .outcome", timeout=_WAIT_MS)

    assert page.inner_text(".save-bar .outcome") == words.KENNIS_SAVED
    assert (
        load_settings().retrieval.default_collections
        == "literature notes docs annotations"
    )
    # The section was replaced by the save, and the script drew it again:
    # the listed ones first, in the order saved, then the one left out.
    assert page.locator(".order-chips").is_visible()
    assert not page.locator(f'input[name="{_ORDER_KEY}"]').is_visible()
    assert _chips(page) == ["literature", "notes", "docs", "annotations", "context"]


def test_the_save_button_is_in_view_before_any_scrolling(
    page: playwright.Page, address: str
) -> None:
    """The reason for the bar: on a long tab the button was below the fold
    and what a save came to was said above it (Brian, 2026-11-13)."""
    page.set_viewport_size({"width": 1100, "height": 520})
    _open_settings(page, address, "documents")

    assert page.evaluate("document.querySelector('main').scrollHeight") > 520, (
        "the tab fits the window, so this shows nothing"
    )
    box = page.locator(".save-bar button[type=submit]").bounding_box()
    assert box is not None
    # At the pane's foot, with no row showing under it: a sticky offset is
    # measured inside the pane's own padding, and at 0 the bar floated.
    bar_foot, pane_foot = page.evaluate(
        "[document.querySelector('.save-bar').getBoundingClientRect().bottom,"
        " document.querySelector('main').getBoundingClientRect().bottom]"
    )
    assert abs(bar_foot - pane_foot) <= 2, (bar_foot, pane_foot)
    assert box["y"] >= 0 and box["y"] + box["height"] <= 520, box
    filled = page.eval_on_selector(
        ".save-bar button[type=submit]",
        "button => getComputedStyle(button).backgroundColor",
    )
    ground = page.evaluate("getComputedStyle(document.body).backgroundColor")
    assert filled != ground


def test_the_current_tab_is_the_filled_one(page: playwright.Page, address: str) -> None:
    _open_settings(page, address, "system")

    filled = page.eval_on_selector_all(
        ".settings-tab",
        "tabs => tabs.filter(tab => getComputedStyle(tab).backgroundColor === "
        "getComputedStyle(document.querySelector('.save-bar .primary'))"
        ".backgroundColor).map(tab => tab.textContent.trim())",
    )
    assert filled == ["System"]


# ---------------------------------------------------------------------------
# Annotating a selection, and its highlight (#50, unit 2)

_ANNOTATED_NOTE = (
    "# Phase notes\n\n"
    "Phase *gains* drift slowly, see [the paper](https://example.org/p) for "
    "details. The model is $\\phi_{pq} = 1$ here. Later the gains drift slowly again.\n"
)


def _the_annotated_note(page: playwright.Page, tmp_path: Path) -> None:
    """A note with an emphasis, a link and maths, its page opened."""
    source = tmp_path / "sources" / "phase.md"
    source.write_text(_ANNOTATED_NOTE, encoding="utf-8")
    run = CliRunner()
    assert run.invoke(main, ["corpus", "add", "-n", str(source)]).exit_code == 0
    assert run.invoke(main, ["corpus", "index"]).exit_code == 0
    page.fill("input[name=q]", "phase gains drift")
    page.wait_for_selector("#hits .hit a.title", timeout=_WAIT_MS)
    page.click("#hits .hit a.title")
    page.wait_for_selector("article[data-annotate-document] .katex", timeout=_WAIT_MS)


# Selects from the start of one word to the end of another, both in the
# article's text as the reader sees it.
_SELECT = """([first, last, after]) => {
  const article = document.querySelector('article[data-annotate-document]');
  const walker = document.createTreeWalker(article, NodeFilter.SHOW_TEXT);
  let start = null, end = null, seen = !after;
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (node.parentElement.closest('.katex-mathml')) { continue; }
    const from = seen ? 0 : node.data.indexOf(after);
    if (from < 0) { continue; }
    seen = true;
    if (!start && node.data.includes(first, from)) {
      start = [node, node.data.indexOf(first, from)];
    }
    if (start && node.data.includes(last)) {
      end = [node, node.data.indexOf(last) + last.length];
    }
  }
  const range = document.createRange();
  range.setStart(start[0], start[1]);
  range.setEnd(end[0], end[1]);
  const selection = window.getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
}"""


_MARK_DIALOG_SETTLED = """() => {
  delete document.documentElement.dataset.dialogSettled;
  document.body.addEventListener('htmx:afterSettle', (event) => {
    if (event.detail.target && event.detail.target.id === 'dialog') {
      document.documentElement.dataset.dialogSettled = 'yes';
    }
  });
}"""


def _annotate(
    page: playwright.Page, first: str, last: str, comment: str, after: str = ""
) -> None:
    # Offered for a selection and for nothing else: a `hidden` the layout
    # overrode once drew it under the text of every page.
    assert not page.is_visible(".annotate-selection")
    page.evaluate(_SELECT, [first, last, after])
    page.wait_for_selector(".annotate-selection", state="visible", timeout=_WAIT_MS)
    # htmx gives the `autofocus` field the focus again when the swap settles,
    # 20 ms after the dialog's own focus; a comment typed between the two
    # went into the tags (measured: one run in three). A person is not that
    # quick, so the test waits for the settle, which it marks on the page.
    page.evaluate(_MARK_DIALOG_SETTLED)
    page.click(".annotate-selection")
    page.wait_for_selector(".annotate-selection", state="hidden", timeout=_WAIT_MS)
    page.wait_for_selector(
        "html[data-dialog-settled]", state="attached", timeout=_WAIT_MS
    )
    assert page.is_visible("dialog form.annotate")
    page.fill("dialog form.annotate input[name=tags]", "calibration")
    page.fill("dialog form.annotate textarea[name=comment]", comment)
    page.click("dialog form.annotate button[type=submit]")
    page.wait_for_selector(
        "article[data-annotate-document][data-highlighted='1']",
        timeout=_WAIT_MS,
    )
    # The text and the inspector are asked for again separately.
    page.wait_for_selector("#document-annotations li.annotation-row", timeout=_WAIT_MS)


def _highlighted(page: playwright.Page) -> list[str]:
    return [
        " ".join(one["text"].split())
        for one in page.evaluate("window.kennisAnnotations()")
    ]


def test_a_selection_across_an_emphasis_and_a_link_is_annotated_and_highlighted(
    page: playwright.Page, corpus: Path
) -> None:
    from kennis.engine.annotations import read_annotations

    _the_annotated_note(page, corpus)

    _annotate(page, "gains", "details", "Why slowly?")

    (annotation,) = read_annotations(corpus / "corpus" / "annotations.json").annotations
    assert annotation.selector is not None
    assert annotation.selector.exact == (
        "gains* drift slowly, see [the paper](https://example.org/p) for details"
    )
    assert annotation.comment == "Why slowly?"
    assert _highlighted(page) == ["gains drift slowly, see the paper for details"]
    assert "Why slowly?" in page.inner_text("#document-annotations")


# Each range the passages' highlight holds, with the text of its passage
# before it, as the reader sees them.
_PASSAGE_HIGHLIGHTS = """() => {
  const found = [];
  for (const [name, drawn] of CSS.highlights) {
    if (!name.startsWith('annotated-passage')) { continue; }
    for (const range of drawn) {
      const passage = range.startContainer.parentElement.closest('[data-annotated]');
      const before = document.createRange();
      before.setStart(passage, 0);
      before.setEnd(range.startContainer, range.startOffset);
      found.push({ name, text: range.toString(), before: before.toString() });
    }
  }
  return found;
}"""


def test_a_passage_kept_to_a_tag_highlights_the_words_the_tag_is_on(
    page: playwright.Page, address: str, corpus: Path
) -> None:
    """The second of two equal phrases is annotated; the search passage
    draws that one, by its place in the passage (#50, unit 3b)."""
    _the_annotated_note(page, corpus)
    _annotate(page, "gains", "slowly", "The second time.", after="Later")

    page.goto(f"{address}&q=phase&scope=notes&tag=calibration")
    page.wait_for_selector(
        "#hits [data-annotated][data-highlighted='1']", timeout=_WAIT_MS
    )

    ((drawn),) = page.evaluate(_PASSAGE_HIGHLIGHTS)
    # The same three words open the note's first sentence.
    assert " ".join(drawn["text"].split()) == "gains drift slowly"
    assert " ".join(drawn["before"].split()).endswith("here. Later the")
    # In the colour of the tag the search was kept to.
    assert drawn["name"] == f"annotated-passage-{colour_of('calibration', {})}"


# A highlight's paint, as the browser resolved it on the article's text.
_HIGHLIGHT_STYLE = """(name) => {
  const text = document.querySelector('article[data-annotate-document] p');
  const style = getComputedStyle(text, `::highlight(${name})`);
  return { wash: style.backgroundColor, rule: style.textDecorationColor };
}"""


def _rgb(colour: str) -> str:
    red, green, blue = (int(colour[at : at + 2], 16) for at in (1, 3, 5))
    return f"rgb({red}, {green}, {blue})"


def test_an_annotation_is_highlighted_in_its_tag_s_colour(
    page: playwright.Page, corpus: Path
) -> None:
    _the_annotated_note(page, corpus)
    _annotate(page, "gains", "details", "Why slowly?")

    (drawn,) = page.evaluate("window.kennisAnnotations()")

    assert drawn["paint"] == f"annotation-{colour_of('calibration', {})}"
    # Drawn under that name: the computed paint below is the rule's,
    # whether or not a range is drawn under it.
    assert (
        page.evaluate(
            "(name) => CSS.highlights.has(name) ? CSS.highlights.get(name).size : 0",
            drawn["paint"],
        )
        == 1
    )
    assert not page.evaluate("CSS.highlights.has('annotation')")
    tagged = page.evaluate(_HIGHLIGHT_STYLE, drawn["paint"])
    # The tag's own colour, as the page resolves it: not merely other than
    # the brand's, which a name with no rule at all would also be.
    colour = page.evaluate(
        """(name) => {
          const probe = document.createElement('span');
          probe.style.color = `var(--tag-${name})`;
          document.body.appendChild(probe);
          const resolved = getComputedStyle(probe).color;
          probe.remove();
          return resolved;
        }""",
        colour_of("calibration", {}),
    )
    assert tagged["rule"] == colour
    assert tagged["wash"] != page.evaluate(_HIGHLIGHT_STYLE, "annotation")["wash"]


def test_a_typed_colour_is_highlighted_in_each_theme_s_own_value(
    page: playwright.Page, corpus: Path
) -> None:
    from kennis.gui.theme import tag_colour_on

    _the_annotated_note(page, corpus)
    _annotate(page, "gains", "details", "Why slowly?")
    typed = "#8a5a00"
    answered = CliRunner().invoke(main, ["tag", "--colour", typed, "calibration"])
    assert answered.exit_code == 0, answered.output
    light, dark = tag_colour_on(typed, "light"), tag_colour_on(typed, "dark")
    assert light != dark, "the fixture no longer exercises the themes"

    page.reload()
    page.wait_for_selector(
        "article[data-annotate-document][data-highlighted='1']", timeout=_WAIT_MS
    )
    (drawn,) = page.evaluate("window.kennisAnnotations()")
    assert drawn["paint"] == "annotation-8a5a00"
    page.evaluate("document.documentElement.dataset.theme = 'light'")
    assert page.evaluate(_HIGHLIGHT_STYLE, drawn["paint"])["rule"] == _rgb(light)
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    assert page.evaluate(_HIGHLIGHT_STYLE, drawn["paint"])["rule"] == _rgb(dark)


def test_a_selection_across_maths_is_kept_as_its_tex(
    page: playwright.Page, corpus: Path
) -> None:
    from kennis.engine.annotations import read_annotations

    _the_annotated_note(page, corpus)

    _annotate(page, "model", "here", "the model")

    (annotation,) = read_annotations(corpus / "corpus" / "annotations.json").annotations
    assert annotation.selector is not None
    # The drawing of this maths ("phi" as a Greek letter run into "pq") has
    # none of its TeX's words, so only the TeX can be found (#352).
    assert annotation.selector.exact == "model is $\\phi_{pq} = 1$ here"


def test_a_highlight_opens_its_annotation_which_can_be_deleted(
    page: playwright.Page, corpus: Path
) -> None:
    _the_annotated_note(page, corpus)
    _annotate(page, "gains", "details", "Why slowly?")
    point = page.evaluate(
        """() => {
          const article = document.querySelector('article[data-annotate-document]');
          const walker = document.createTreeWalker(article, NodeFilter.SHOW_TEXT);
          while (walker.nextNode()) {
            const node = walker.currentNode;
            const at = node.data.indexOf('slowly');
            if (at < 0) { continue; }
            const range = document.createRange();
            range.setStart(node, at + 1);
            range.setEnd(node, at + 2);
            const box = range.getBoundingClientRect();
            return [box.left + box.width / 2, box.top + box.height / 2];
          }
        }"""
    )
    page.evaluate("window.getSelection().removeAllRanges()")

    page.mouse.click(point[0], point[1])
    page.wait_for_selector("dialog form.annotation-delete", timeout=_WAIT_MS)
    page.click("dialog form.annotation-delete button[type=submit]")

    page.wait_for_selector(
        "article[data-annotate-document][data-highlighted='0']",
        timeout=_WAIT_MS,
    )
    assert _highlighted(page) == []


def test_a_highlight_moves_no_line_of_the_document(
    page: playwright.Page, corpus: Path
) -> None:
    _the_annotated_note(page, corpus)
    _annotate(page, "gains", "details", "Why slowly?")
    drawn = page.evaluate(_BOXES)

    page.evaluate("CSS.highlights.clear()")

    assert page.evaluate(_BOXES) == drawn


def test_the_second_of_two_equal_phrases_is_annotated_and_drawn_there(
    page: playwright.Page, corpus: Path
) -> None:
    from kennis.engine.annotations import read_annotations

    _the_annotated_note(page, corpus)

    _annotate(page, "gains", "slowly", "the later one", after="Later")

    (annotation,) = read_annotations(corpus / "corpus" / "annotations.json").annotations
    assert annotation.selector is not None
    assert annotation.selector.prefix.endswith("Later the ")
    (drawn,) = page.evaluate("window.kennisAnnotations()")
    assert " ".join(drawn["text"].split()) == "gains drift slowly"
    assert drawn["before"].endswith("Later the ")


# ---------------------------------------------------------------------------
# A setting back to its default (#666)
# ---------------------------------------------------------------------------


def _reset_of(page: playwright.Page, key: str) -> playwright.Locator:
    return page.locator(f'.setting[data-key="{key}"] .setting-reset')


def test_a_reset_button_puts_a_choice_back_and_save_writes_it(
    page: playwright.Page, address: str
) -> None:
    from kennis.engine.settings import load_settings
    from kennis.engine.setup import apply_answers

    apply_answers({"conversion.quality": "fast"})
    _open_settings(page, address, "documents")
    quality = page.locator('select[name="conversion.quality"]')
    assert quality.input_value() == "fast"
    assert not _reset_of(page, "conversion.device").is_visible()

    _reset_of(page, "conversion.quality").click()
    page.wait_for_function(
        "() => document.querySelector('select[name=\"conversion.quality\"]')"
        ".value === 'best'",
        timeout=_WAIT_MS,
    )

    assert load_settings().conversion.quality == "fast", "a reset writes nothing"
    assert not _reset_of(page, "conversion.quality").is_visible()
    page.click(".save-bar button[type=submit]")
    page.wait_for_selector(".save-bar .outcome", timeout=_WAIT_MS)
    assert load_settings().conversion.quality == "best"
    assert page.locator(".save-bar .outcome").inner_text() == words.back_to_default(
        [words.SETTING_NAMES["conversion.quality"]]
    )


def test_a_field_typed_over_its_saved_default_offers_the_reset(
    page: playwright.Page, address: str
) -> None:
    """Trial 8.10 (#726): "Meaning model" saved at its default and then
    typed over, or emptied, showed no reset button, because the button was
    drawn only for a saved value off the default; after a refused empty
    save the default had to be retyped."""
    key = "literature.request_delay"
    _open_settings(page, address, "documents")
    field = page.locator(f'input[name="{key}"]')
    assert field.get_attribute("data-default") == "3.0"
    assert not _reset_of(page, key).is_visible()

    field.fill("7")
    assert _reset_of(page, key).is_visible()

    field.fill("")
    assert _reset_of(page, key).is_visible()

    # 3 is 3.0: compared as a number, as Save's own check compares.
    field.fill("3")
    assert not _reset_of(page, key).is_visible()


def test_a_reset_button_puts_the_chips_back(
    page: playwright.Page, address: str
) -> None:
    from kennis.engine.setup import apply_answers

    apply_answers({_ORDER_KEY: "notes docs"})
    _open_settings(page, address, "searching")
    assert _order_field(page) == "notes docs"

    _reset_of(page, _ORDER_KEY).click()
    page.wait_for_function(
        f"() => document.querySelector('input[name=\"{_ORDER_KEY}\"]').value"
        " === 'context literature docs notes annotations'",
        timeout=_WAIT_MS,
    )

    assert page.locator(".order-chips").is_visible()
    assert _chips(page) == ["context", "literature", "docs", "notes", "annotations"]
    assert page.locator(".order-chip[data-left-out]").count() == 0


def test_an_emptied_number_is_refused_and_kept(
    page: playwright.Page, address: str
) -> None:
    """Empty is a value, and not a number (#700); the reset button is the
    way back to the default."""
    from kennis.engine.settings import load_settings
    from kennis.engine.setup import apply_answers

    apply_answers({"literature.request_delay": "15"})
    _open_settings(page, address, "documents")
    field = page.locator('input[name="literature.request_delay"]')
    assert field.get_attribute("placeholder") == words.UNSET

    field.fill("")
    page.click(".save-bar button[type=submit]")
    page.wait_for_selector(".save-bar .outcome", timeout=_WAIT_MS)

    assert load_settings().literature.request_delay == 15.0
    assert page.locator(".save-bar .outcome").inner_text() == words.KENNIS_NOT_SAVED


# ---------------------------------------------------------------------------
# Save is disabled while nothing differs from what is saved (2026-11-24)
# ---------------------------------------------------------------------------


def _save_disabled(page: playwright.Page) -> bool:
    return page.locator(".kennis-settings .save-bar button[type=submit]").is_disabled()


def test_save_is_disabled_until_a_field_differs(
    page: playwright.Page, address: str
) -> None:
    _open_settings(page, address, "documents")
    assert _save_disabled(page)

    field = page.locator('input[name="literature.request_delay"]')
    field.fill("15")
    assert not _save_disabled(page)

    # The same number written another way is no change.
    field.fill("3")
    assert _save_disabled(page)

    page.locator('input[name="conversion.repair_ligatures"][type=checkbox]').uncheck()
    assert not _save_disabled(page)
    page.locator('input[name="conversion.repair_ligatures"][type=checkbox]').check()
    assert _save_disabled(page)


def test_a_reset_enables_save_and_a_save_disables_it(
    page: playwright.Page, address: str
) -> None:
    from kennis.engine.setup import apply_answers

    apply_answers({"conversion.quality": "fast"})
    _open_settings(page, address, "documents")
    assert _save_disabled(page)

    _reset_of(page, "conversion.quality").click()
    page.wait_for_function(
        "() => document.querySelector('select[name=\"conversion.quality\"]')"
        ".value === 'best'",
        timeout=_WAIT_MS,
    )
    assert not _save_disabled(page)

    # Read inside the swap's own event, after `unsaved.js`'s listener: the
    # page must never show the saved section with Save still lit. Read
    # after the outcome appeared instead, a check after `afterSettle` raced
    # it on CI (2026-11-25).
    page.evaluate(
        """() => document.body.addEventListener("htmx:afterSwap", () => {
            const save = document.querySelector(
                ".kennis-settings .save-bar button[type=submit]");
            window.saveDisabledAtSwap = save ? save.disabled : null;
        })"""
    )
    page.click(".save-bar button[type=submit]")
    page.wait_for_selector(".save-bar .outcome", timeout=_WAIT_MS)
    assert page.evaluate("() => window.saveDisabledAtSwap") is True
    assert _save_disabled(page)


def test_moving_a_chip_enables_save(page: playwright.Page, address: str) -> None:
    """`order.js` writes the field itself, which fires no event."""
    _open_settings(page, address, "searching")
    assert _save_disabled(page)

    page.locator('.order-chip[data-value="docs"] [data-move="earlier"]').click()

    assert not _save_disabled(page)


def test_a_disabled_save_looks_disabled(page: playwright.Page, address: str) -> None:
    """Brian prefers what is seen to what is said: a disabled Save that
    looks like an enabled one says nothing."""
    _open_settings(page, address, "documents")
    save = ".kennis-settings .save-bar button[type=submit]"
    opacity = f"() => getComputedStyle(document.querySelector('{save}')).opacity"
    assert _save_disabled(page)
    dimmed = float(page.evaluate(opacity))

    page.locator('input[name="literature.request_delay"]').fill("15")

    assert not _save_disabled(page)
    assert float(page.evaluate(opacity)) == 1.0
    assert dimmed <= 0.6


def test_text_is_wide_unless_the_reader_chose_otherwise(page: playwright.Page) -> None:
    """Brian, 2026-11-25: wide suits papers better than the reading
    measure, which stays one choice away."""
    width = (
        "() => getComputedStyle(document.documentElement)"
        ".getPropertyValue('--text').trim()"
    )

    assert page.evaluate(width) == "56rem"

    page.evaluate(
        "() => { document.cookie = 'width=reading; path=/; samesite=strict'; }"
    )
    page.reload()
    page.wait_for_selector("input[name=q]", timeout=_WAIT_MS)

    assert page.evaluate(width) not in ("56rem", "none", "")
    assert page.evaluate("() => document.documentElement.dataset.width") == "reading"


def test_the_palette_selects_the_entry_whose_name_begins_with_what_is_typed(
    page: playwright.Page,
) -> None:
    """Trial 8.2 (#726): typing "Packs" kept the first entry containing it
    selected, the action "Sync packs", so Enter opened the sync dialog and
    not the Packs page."""
    page.keyboard.press("Control+k")
    page.wait_for_selector("#dialog .palette-input", timeout=_WAIT_MS)

    page.fill("#dialog .palette-input", "packs")

    chosen = page.inner_text("#dialog [role=option][aria-selected=true]")
    assert chosen.splitlines()[0].strip().casefold().startswith("packs"), chosen
