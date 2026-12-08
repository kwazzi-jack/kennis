"""Back, forward and reload, page by page (Brian, 2026-12-02, #741; sketch
`2026-12-06-back-forward-reload`).

Measured first by walking the window over a copy of Brian's corpus. Only
the search changes the address without a navigation (`HX-Push-Url`); every
other page is a link the server answers, and a dialog is not a step in the
history. What a step shows is read from the page: the address, the main
heading, the search box, its scope and mode, and whether recent searches
are drawn.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
import uvicorn
from click.testing import CliRunner

from kennis.cli.__main__ import main
from kennis.context import existing_corpus
from kennis.gui.app import new_token
from kennis.service.app import build_service_app
from kennis.service.serve import ANY_PORT, HOST, port_of

playwright = pytest.importorskip("playwright.sync_api")

pytestmark = pytest.mark.browser

NOTES = (
    "Calibration of antenna gains drifts on long tracks.",
    "Calibration of the bandpass uses a bright source.",
    "Imaging weights trade resolution for sensitivity.",
)


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    run = CliRunner()
    assert run.invoke(main, ["corpus", "init"]).exit_code == 0
    for text in NOTES:
        assert run.invoke(main, ["remember", text]).exit_code == 0
    assert run.invoke(main, ["corpus", "index"]).exit_code == 0
    token = new_token()
    app = build_service_app(
        token, existing_corpus().corpus_root, on_stop=threading.Event().set
    )
    server = uvicorn.Server(
        uvicorn.Config(app, host=HOST, port=ANY_PORT, log_level="warning")
    )
    runner = threading.Thread(target=server.run, daemon=True)
    runner.start()
    yield f"http://{HOST}:{port_of(server)}/?token={token}"
    app.state.presence.end()
    server.should_exit = True
    runner.join(timeout=10)


@dataclass(frozen=True)
class Shown:
    path: str
    heading: str
    query: str
    scope: str
    mode: str
    hits: int
    recents: bool


_READ = """() => {
  const q = document.querySelector('header input[name=q]');
  const scope = document.querySelector('header select[name=scope]');
  const mode = document.querySelector('header select[name=mode]');
  const h1 = document.querySelector('main h1');
  return {path: location.pathname + location.search,
          heading: h1 ? h1.textContent.trim() : '',
          query: q ? q.value : '', scope: scope ? scope.value : '',
          mode: mode ? mode.value : '',
          hits: document.querySelectorAll('#hits .hit').length,
          recents: !!document.querySelector('#recents h2')};
}"""


def shown(page: playwright.Page) -> Shown:
    page.wait_for_load_state("domcontentloaded")
    return Shown(**page.evaluate(_READ))


def searched(page: playwright.Page, query: str) -> Shown:
    """Typed into the box, and read once the address names it."""
    page.fill("header input[name=q]", query)
    page.wait_for_function(
        "q => new URLSearchParams(location.search).get('q') === q", arg=query
    )
    page.wait_for_function(
        "() => !document.querySelector('#hits.htmx-request, .htmx-request #hits')"
    )
    return shown(page)


def moved(page: playwright.Page, step: str) -> Shown:
    """Back or forward, read once the server has drawn the page it lands
    on. A search's entries are pushed addresses; popping one, htmx keeps
    no snapshot (`hx-history="false"`, #383) and asks the server for the
    address, swapping its page into `<body>`. So the `<main>` that was
    showing is replaced, never restored."""
    page.evaluate("() => { document.querySelector('main').dataset.before = '1'; }")
    page.go_back() if step == "back" else page.go_forward()
    page.wait_for_function("() => !document.querySelector('main[data-before]')")
    return shown(page)


@pytest.fixture
def page(served: str) -> Iterator[playwright.Page]:
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=os.environ.get("KENNIS_TEST_CHROMIUM") or None
        )
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(served)
        page.wait_for_selector("header input[name=q]")
        # A first search, so the home page has recents to show.
        page.select_option("header select[name=mode]", "bm25")
        searched(page, "imaging")
        page.fill("header input[name=q]", "")
        page.wait_for_function("() => !!document.querySelector('#recents h2')")
        yield page
        browser.close()


def test_a_typed_search_is_the_page_its_reload_draws(page: playwright.Page) -> None:
    typed = searched(page, "calibration")
    page.reload()

    assert shown(page) == typed
    assert typed.hits > 0
    assert not typed.recents


def test_back_and_forward_restore_each_search(page: playwright.Page) -> None:
    first = searched(page, "calibration")
    second = searched(page, "calibration gains")

    assert moved(page, "back") == first
    assert moved(page, "forward") == second


def test_back_to_the_empty_box_shows_the_recents(page: playwright.Page) -> None:
    searched(page, "calibration")

    back = moved(page, "back")
    assert back.query == ""
    assert back.recents


def test_back_and_forward_restore_the_scope(page: playwright.Page) -> None:
    """#383: the box and the address once disagreed after Back."""
    everywhere = searched(page, "calibration")
    page.select_option("header select[name=scope]", "notes")
    page.wait_for_function("() => location.search.includes('scope=notes')")
    in_notes = shown(page)

    assert moved(page, "back") == everywhere
    assert moved(page, "forward") == in_notes


def test_a_document_reloads_as_itself_and_back_returns_to_the_results(
    page: playwright.Page,
) -> None:
    results = searched(page, "bandpass")
    page.locator("#hits a[href^='/document/']:visible").first.click()
    page.wait_for_url("**/document/**")
    document = shown(page)

    page.reload()
    assert shown(page) == document
    assert moved(page, "back") == results


@pytest.mark.parametrize(
    "path",
    ["/corpus", "/activity", "/packs", "/tags", "/settings", "/settings?tab=documents"],
)
def test_every_page_reloads_as_itself(page: playwright.Page, path: str) -> None:
    page.goto(page.url.split("/?")[0] + path)
    before = shown(page)

    page.reload()

    assert shown(page) == before
    assert before.path == path


def test_a_settings_tab_is_a_step_back_can_undo(page: playwright.Page) -> None:
    page.goto(page.url.split("/?")[0] + "/settings")
    page.locator("a[href*='tab=documents']").first.click()
    page.wait_for_url("**tab=documents")

    assert moved(page, "back").path == "/settings"


# ---------------------------------------------------------------------------
# Brian's answers (2026-12-08, #741, #755)


def opened_note(page: playwright.Page) -> None:
    """The Note action's dialog, with words typed in it."""
    page.click("header a.action[href='/remember']")
    page.wait_for_selector("#dialog dialog[open] textarea")
    page.fill("#dialog dialog[open] textarea", "half a thought")


def test_back_closes_an_open_dialog_and_stays_on_the_page(
    page: playwright.Page,
) -> None:
    results = searched(page, "calibration")
    opened_note(page)
    page.evaluate("() => { document.querySelector('main').dataset.before = '1'; }")

    page.go_back()
    page.wait_for_function("() => !document.querySelector('#dialog dialog')")
    # Long enough for a redraw htmx asked the server for to have landed.
    page.wait_for_timeout(300)

    assert shown(page) == results
    # The page under the dialog was not drawn again by the server.
    assert page.evaluate("() => !!document.querySelector('main[data-before]')")


def test_escape_closes_an_open_dialog_and_stays_on_the_page(
    page: playwright.Page,
) -> None:
    results = searched(page, "calibration")
    opened_note(page)
    page.evaluate("() => { document.querySelector('main').dataset.before = '1'; }")

    page.keyboard.press("Escape")
    page.wait_for_function("() => !document.querySelector('#dialog dialog')")
    page.wait_for_timeout(300)

    assert shown(page) == results
    # Taking the dialog's step back did not have the page drawn again.
    assert page.evaluate("() => !!document.querySelector('main[data-before]')")


@pytest.mark.parametrize("closing", ["Escape", "close button"])
def test_after_a_dialog_is_closed_back_leaves_the_page_at_once(
    page: playwright.Page, closing: str
) -> None:
    first = searched(page, "calibration")
    searched(page, "calibration gains")
    opened_note(page)
    if closing == "Escape":
        page.keyboard.press("Escape")
    else:
        page.click("#dialog dialog[open] [data-close]")
    page.wait_for_function("() => !document.querySelector('#dialog dialog')")
    page.wait_for_timeout(200)

    assert moved(page, "back") == first


def test_choosing_a_mode_with_an_empty_box_takes_no_step(
    page: playwright.Page,
) -> None:
    steps = page.evaluate("() => history.length")

    page.select_option("header select[name=mode]", "hybrid")
    page.wait_for_function("() => location.search.includes('mode=hybrid')")

    assert page.evaluate("() => history.length") == steps
    assert shown(page).recents


def test_a_mode_chosen_for_a_search_is_still_a_step(page: playwright.Page) -> None:
    keywords = searched(page, "calibration")
    steps = page.evaluate("() => history.length")

    page.select_option("header select[name=mode]", "hybrid")
    page.wait_for_function("() => location.search.includes('mode=hybrid')")

    assert page.evaluate("() => history.length") == steps + 1
    assert moved(page, "back") == keywords
