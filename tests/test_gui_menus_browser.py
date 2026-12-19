"""One menu everywhere, measured in a browser (Brian, 2026-12-02, #739;
sketch `2026-12-06-one-menu`).

What only a browser can see: a menu is opaque and inside the window, flips
above its button at the window's foot, moves by the arrow keys and gives
the focus back on Escape, opens by right-click where it is offered and
nowhere else, and only one is open at a time. The bar over a selection sits
above the selected lines, never over the line under them.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs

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
    "Calibration of the flux scale needs a known source.",
)
LONG_NOTE = "\n\n".join(
    f"Paragraph {number} says calibration solves for the gains of each antenna "
    "over an interval chosen for the signal to noise."
    for number in range(1, 9)
)
WAIT_MS = 10_000


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    run = CliRunner()
    assert run.invoke(main, ["corpus", "init"]).exit_code == 0
    for text in (*NOTES, LONG_NOTE):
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


@pytest.fixture
def driver(served: str) -> Iterator[playwright.Playwright]:
    with playwright.sync_playwright() as started:
        yield started


def opened(
    driver: playwright.Playwright,
    served: str,
    path: str,
    height: int = 900,
    width: int = 1100,
) -> playwright.Page:
    """A page at `path`, after the token's address set the cookie."""
    browser = driver.chromium.launch(
        executable_path=os.environ.get("KENNIS_TEST_CHROMIUM") or None
    )
    context = browser.new_context(viewport={"width": width, "height": height})
    context.grant_permissions(["clipboard-read", "clipboard-write"])
    page = context.new_page()
    page.goto(served)
    page.wait_for_selector("header input[name=q]", timeout=WAIT_MS)
    page.goto(served.split("/?")[0] + path)
    return page


RESULTS = "/?q=calibration&scope=notes&mode=bm25"


@pytest.fixture
def results(driver: playwright.Playwright, served: str) -> playwright.Page:
    page = opened(driver, served, RESULTS)
    page.wait_for_selector("li.hit .hit-head", timeout=WAIT_MS)
    return page


_OPEN_ITEMS = """() => {
  const open = document.querySelectorAll('details.menu[open]');
  if (open.length !== 1) { return {count: open.length}; }
  const items = open[0].querySelector('.menu-items');
  const box = items.getBoundingClientRect();
  const button = open[0].querySelector('summary').getBoundingClientRect();
  const head = items.querySelector('.menu-head');
  return {
    count: 1,
    top: box.top, bottom: box.bottom, left: box.left, right: box.right,
    buttonTop: button.top,
    width: window.innerWidth, height: window.innerHeight,
    ground: getComputedStyle(items).backgroundColor,
    head: head ? head.textContent.trim() : '',
    focused: document.activeElement ? document.activeElement.textContent.trim() : '',
    entries: Array.from(items.querySelectorAll('.item'))
      .filter((item) => item.offsetParent !== null)
      .map((item) => item.textContent.trim()),
  };
}"""


def shown_menu(page: playwright.Page) -> dict[str, object]:
    """The open menu as drawn, read two frames after it was placed: read in
    the same frame, its box was still where the stylesheet put it."""
    page.evaluate(
        "() => new Promise((done) => "
        "requestAnimationFrame(() => requestAnimationFrame(done)))"
    )
    found: dict[str, object] = page.evaluate(_OPEN_ITEMS)
    return found


def inside_window(menu: dict[str, object]) -> bool:
    return (
        float(str(menu["top"])) >= 0
        and float(str(menu["left"])) >= 0
        and float(str(menu["bottom"])) <= float(str(menu["height"]))
        and float(str(menu["right"])) <= float(str(menu["width"]))
    )


def open_first_hit_menu(page: playwright.Page) -> dict[str, object]:
    page.locator("li.hit .hit-actions summary.menu-button").first.click()
    page.wait_for_selector(
        "details.menu[open][data-button-top] .menu-items", timeout=WAIT_MS
    )
    return shown_menu(page)


def test_a_hit_s_menu_is_opaque_inside_the_window_and_names_its_document(
    results: playwright.Page,
) -> None:
    menu = open_first_hit_menu(results)

    assert menu["count"] == 1
    assert inside_window(menu)
    assert menu["ground"] not in ("rgba(0, 0, 0, 0)", "transparent")
    title = results.locator("li.hit a.title").first.text_content() or ""
    assert menu["head"] == title.strip()
    assert menu["entries"][:2] == ["Open at this passage", "Tag this passage"]


def test_the_keyboard_moves_through_a_menu_and_escape_gives_the_focus_back(
    results: playwright.Page,
) -> None:
    open_first_hit_menu(results)
    first = shown_menu(results)
    entries = first["entries"]
    assert isinstance(entries, list)
    assert first["focused"] == entries[0]

    results.keyboard.press("ArrowDown")
    assert shown_menu(results)["focused"] == entries[1]
    results.keyboard.press("End")
    assert shown_menu(results)["focused"] == entries[-1]
    results.keyboard.press("ArrowDown")
    assert shown_menu(results)["focused"] == entries[0]
    results.keyboard.press("Escape")

    assert (
        results.evaluate("document.querySelectorAll('details.menu[open]').length") == 0
    )
    assert results.evaluate(
        "document.activeElement.matches('li.hit .hit-actions summary.menu-button')"
    )


def test_a_menu_at_the_window_s_foot_opens_above_its_button(
    driver: playwright.Playwright, served: str
) -> None:
    page = opened(driver, served, RESULTS, height=330)
    page.wait_for_selector("li.hit .hit-head", timeout=WAIT_MS)
    last = page.locator("li.hit .hit-actions summary.menu-button").last
    # The button brought to the window's foot before the menu opens, since
    # a scroll closes an open one.
    # Instant, and settled over two frames: a scroll still moving when the
    # menu opened moved its button, which closes it.
    last.evaluate(
        """(button) => new Promise((done) => {
          button.scrollIntoView({block: 'end', behavior: 'instant'});
          requestAnimationFrame(() => requestAnimationFrame(done));
        })"""
    )
    box = last.bounding_box()
    assert box is not None
    room_below = page.evaluate("innerHeight") - box["y"]
    # The mouse at the button, as a person clicks: Playwright's own click
    # scrolled the results by itself before pressing.
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.wait_for_selector(
        "details.menu[open][data-button-top] .menu-items", timeout=WAIT_MS
    )
    menu = shown_menu(page)
    height = float(str(menu["bottom"])) - float(str(menu["top"]))
    assert room_below < height, "the fixture no longer puts the button at the foot"

    assert inside_window(menu)
    assert float(str(menu["bottom"])) <= float(str(menu["buttonTop"])) + 1


def test_one_menu_is_open_at_a_time(results: playwright.Page) -> None:
    buttons = results.locator("li.hit .hit-actions summary.menu-button")
    assert buttons.count() >= 2
    buttons.nth(0).click()
    buttons.nth(1).click()

    assert shown_menu(results)["count"] == 1


def test_right_click_on_a_card_s_head_opens_its_menu_at_the_pointer(
    results: playwright.Page,
) -> None:
    head = results.locator("li.hit .hit-head .measures").first
    head.scroll_into_view_if_needed()
    box = head.bounding_box()
    assert box is not None
    results.mouse.click(
        box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, button="right"
    )
    menu = shown_menu(results)

    assert menu["count"] == 1
    assert abs(float(str(menu["top"])) - (box["y"] + box["height"] / 2)) < 6
    assert abs(float(str(menu["left"])) - (box["x"] + box["width"] / 2)) < 6


def test_right_click_on_a_passage_leaves_the_browser_s_own_menu(
    results: playwright.Page,
) -> None:
    prevented = results.evaluate(
        """() => {
          const passage = document.querySelector('li.hit .passage');
          const event = new MouseEvent(
            'contextmenu', {bubbles: true, cancelable: true});
          return !passage.dispatchEvent(event);
        }"""
    )

    assert prevented is False
    assert shown_menu(results)["count"] == 0


def test_a_tree_row_s_menu_opens_by_right_click_and_moves_by_a_dialog(
    driver: playwright.Playwright, served: str
) -> None:
    page = opened(driver, served, "/")
    page.click("li[data-collection='notes'] > details > summary .icon")
    page.wait_for_selector("#pane-branch-notes li.row", timeout=WAIT_MS)
    row = page.locator("#pane-branch-notes li.row").first
    title = (row.locator(".name").text_content() or "").strip()

    row.locator("a.node").click(button="right")
    menu = shown_menu(page)
    assert menu["head"] == title
    assert inside_window(menu)
    page.click("details.menu[open] a.item.move")
    page.wait_for_selector("dialog form.move input[name=group]", timeout=WAIT_MS)
    assert shown_menu(page)["count"] == 0
    page.fill("dialog form.move input[name=group]", "moved")
    page.click("dialog form.move button[type=submit]")

    page.wait_for_selector(
        "#pane-branch-notes li.group[data-group='moved']", timeout=WAIT_MS
    )


_SELECT_WORDS = """(words) => {
  const article = document.querySelector('article[data-annotate-document]');
  const walker = document.createTreeWalker(article, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    const at = node.data.indexOf(words);
    if (at < 0) { continue; }
    const range = document.createRange();
    range.setStart(node, at);
    range.setEnd(node, at + words.length);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    const box = range.getClientRects()[0];
    return {top: box.top, bottom: box.bottom};
  }
  return null;
}"""


def a_document_page(driver: playwright.Playwright, served: str) -> playwright.Page:
    page = opened(driver, served, "/?q=paragraph&scope=notes&mode=bm25")
    page.locator("li.hit a.title").first.click()
    page.wait_for_selector("article[data-annotate-document]", timeout=WAIT_MS)
    return page


def test_the_bar_over_a_selection_sits_above_the_selected_line(
    driver: playwright.Playwright, served: str
) -> None:
    page = a_document_page(driver, served)
    selected = page.evaluate(_SELECT_WORDS, "4 says calibration solves")
    assert selected is not None
    page.wait_for_selector(".selection-bar", state="visible", timeout=WAIT_MS)

    bar = page.locator(".selection-bar").bounding_box()
    assert bar is not None
    assert bar["y"] + bar["height"] <= selected["top"]
    assert page.locator(".selection-bar").get_attribute("data-placed") == "above"


def test_copy_on_the_bar_puts_the_selected_words_on_the_clipboard(
    driver: playwright.Playwright, served: str
) -> None:
    page = a_document_page(driver, served)
    page.evaluate(_SELECT_WORDS, "4 says calibration solves")
    page.wait_for_selector(".selection-bar .copy-selection", state="visible")

    page.click(".selection-bar .copy-selection")
    page.wait_for_function(
        "() => document.querySelector('.copy-selection span').textContent === 'Copied'"
    )

    assert page.evaluate("navigator.clipboard.readText()") == (
        "4 says calibration solves"
    )


PARAGRAPH_4 = (
    "Paragraph 4 says calibration solves for the gains of each antenna "
    "over an interval chosen for the signal to noise."
)
PARAGRAPH_3 = PARAGRAPH_4.replace("Paragraph 4", "Paragraph 3")

# From the start of paragraph 3 into the first word of paragraph 4.
_SELECT_ACROSS = """() => {
  const blocks = Array.from(document.querySelectorAll('article [data-source]'));
  const third = blocks.find((block) => block.textContent.includes('Paragraph 3'));
  const fourth = blocks.find((block) => block.textContent.includes('Paragraph 4'));
  const firstText = (block) =>
    document.createTreeWalker(block, NodeFilter.SHOW_TEXT).nextNode();
  const range = document.createRange();
  range.setStart(firstText(third), 0);
  range.setEnd(firstText(fourth), 'Para'.length);
  const selection = window.getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
}"""


def triple_clicked_paragraph_4(page: playwright.Page) -> None:
    """Paragraph 4 selected as a reader selects a paragraph, once the bar
    has been offered for it."""
    page.locator("article [data-source]", has_text="Paragraph 4").click(click_count=3)
    page.wait_for_selector(".selection-bar .copy-selection", state="visible")


def copied_by_the_bar(page: playwright.Page) -> str:
    page.click(".selection-bar .copy-selection")
    page.wait_for_function(
        "() => document.querySelector('.copy-selection span').textContent === 'Copied'"
    )
    return str(page.evaluate("navigator.clipboard.readText()"))


def test_a_triple_clicked_paragraph_is_copied_without_the_break_after_it(
    driver: playwright.Playwright, served: str
) -> None:
    """The browser ends a triple-click at the start of the next paragraph,
    so the copy carried the break between them as two newlines (#775)."""
    page = a_document_page(driver, served)
    triple_clicked_paragraph_4(page)

    assert copied_by_the_bar(page) == PARAGRAPH_4


def test_the_browser_s_own_copy_of_a_triple_clicked_paragraph_ends_with_it(
    driver: playwright.Playwright, served: str
) -> None:
    page = a_document_page(driver, served)
    triple_clicked_paragraph_4(page)

    page.keyboard.press("Control+C")

    assert page.evaluate("navigator.clipboard.readText()") == PARAGRAPH_4


def test_a_triple_clicked_paragraph_is_annotated_in_that_paragraph(
    driver: playwright.Playwright, served: str
) -> None:
    """Annotate names the blocks the selection begins and ends in; ended in
    the next paragraph, the annotation reached into a block not chosen."""
    page = a_document_page(driver, served)
    triple_clicked_paragraph_4(page)

    with page.expect_request("**/annotate/located") as asked:
        page.click(".selection-bar .annotate-selection")

    sent = parse_qs(asked.value.post_data or "")
    assert sent["first"] == sent["last"]


def test_two_paragraphs_are_copied_with_one_blank_line_between(
    driver: playwright.Playwright, served: str
) -> None:
    """As the browser's own copy joins them: the space between blocks on the
    page is not text, and was copied as a third newline."""
    page = a_document_page(driver, served)
    page.evaluate(_SELECT_ACROSS)
    page.wait_for_selector(".selection-bar .copy-selection", state="visible")

    assert copied_by_the_bar(page) == f"{PARAGRAPH_3}\n\nPara"


def test_a_menu_is_placed_against_the_window_whatever_its_card_s_transform(
    results: playwright.Page,
) -> None:
    """A card in its entry animation has a `translate`, which makes a fixed
    box's place relative to the card; a menu opened then was drawn off the
    window's edge (#751). Held here by giving the card one."""
    results.evaluate(
        "() => { document.querySelector('li.hit').style.translate = '0 1px'; }"
    )
    button = results.locator("li.hit .hit-actions summary.menu-button").first
    box = button.bounding_box()
    assert box is not None

    results.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    results.wait_for_selector(
        "details.menu[open][data-button-top] .menu-items", timeout=WAIT_MS
    )
    menu = shown_menu(results)

    assert inside_window(menu)
    assert abs(float(str(menu["right"])) - (box["x"] + box["width"])) < 6
    assert abs(float(str(menu["top"])) - (box["y"] + box["height"])) < 6


def test_a_tag_chip_is_one_line_however_narrow_its_place(
    driver: playwright.Playwright, served: str
) -> None:
    """#646: the inspector's chip for `to-cite` broke at its hyphen. Measured
    on a chip set in a box too narrow for its name."""
    page = opened(driver, served, "/")
    lines = page.evaluate(
        """() => {
          const box = document.createElement('div');
          box.style.width = '2rem';
          box.innerHTML = '<a class="tag-chip" href="#">to-cite-before-friday</a>';
          document.querySelector('main').append(box);
          const range = document.createRange();
          range.selectNodeContents(box.querySelector('.tag-chip'));
          const rects = Array.from(range.getClientRects());
          const tops = new Set(rects.map((r) => Math.round(r.top)));
          return tops.size;
        }"""
    )

    assert lines == 1
