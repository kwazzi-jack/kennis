"""The tag dialog's picker in a browser (#739 E): what a script adds -
filtering the tags in use as a name is typed, the engine's check drawn
beside the field, and a tick taking the typed name it found.
"""

from __future__ import annotations

from urllib.parse import quote

import pytest
from click.testing import CliRunner

from kennis.cli.__main__ import main
from kennis.context import existing_corpus
from kennis.engine.corpus.collection import Collection
from kennis.links import link_to
from test_gui_menus_browser import WAIT_MS, driver, opened, served

playwright = pytest.importorskip("playwright.sync_api")

pytestmark = pytest.mark.browser

__all__ = ["driver", "served"]

TAGS = ("bandpass", "gains", "to-cite")


@pytest.fixture
def dialog(driver: playwright.Playwright, served: str) -> playwright.Page:
    """The tag dialog of a note, with three tags in use."""
    notes = Collection(root=existing_corpus().corpus_root, name="notes")
    note = next(
        document.id
        for document in notes.contents().documents
        if "bandpass" in document.body
    )
    for name in TAGS:
        answer = CliRunner().invoke(main, ["tag", name, f"id={note}"])
        assert answer.exit_code == 0, answer.output
    page = opened(driver, served, f"/tags/add?link={quote(link_to(note, None))}")
    page.wait_for_selector("form.tag .tag-picker li", timeout=WAIT_MS)
    return page


def shown_tags(page: playwright.Page) -> list[str]:
    return page.eval_on_selector_all(
        ".tag-picker li:not([hidden]) input",
        "(boxes) => boxes.map((box) => box.value)",
    )


def test_typing_keeps_the_tags_that_hold_the_name(dialog: playwright.Page) -> None:
    assert shown_tags(dialog) == list(TAGS)

    dialog.fill("input.tag-names", "ga")
    dialog.dispatch_event("input.tag-names", "input")

    assert shown_tags(dialog) == ["gains"]


def test_a_name_matching_nothing_says_so(dialog: playwright.Page) -> None:
    dialog.fill("input.tag-names", "zzz")
    dialog.dispatch_event("input.tag-names", "input")

    assert shown_tags(dialog) == []
    assert dialog.is_visible(".tag-picker-none")


def test_only_the_last_name_typed_filters(dialog: playwright.Page) -> None:
    dialog.fill("input.tag-names", "fresh, to")
    dialog.dispatch_event("input.tag-names", "input")

    assert shown_tags(dialog) == ["to-cite"]


def test_a_new_name_is_checked_and_offered_a_colour(dialog: playwright.Page) -> None:
    dialog.type("input.tag-names", "fresh")

    dialog.wait_for_selector("#tag-check .tag-new", timeout=WAIT_MS)
    assert dialog.inner_text("#tag-check .tag-new") == "fresh"
    assert dialog.is_checked("#tag-check input[name=colour][value=auto]")
    # The answer is the check's own, never the form's outcome.
    assert dialog.inner_text("#tag-outcome").strip() == ""


def test_ticking_the_tag_being_typed_takes_the_typed_name(
    dialog: playwright.Page,
) -> None:
    dialog.fill("input.tag-names", "fresh, ga")
    dialog.dispatch_event("input.tag-names", "input")

    dialog.check(".tag-picker input[value=gains]")

    assert dialog.input_value("input.tag-names") == "fresh, "
    assert shown_tags(dialog) == list(TAGS)


def test_ticking_a_tag_found_inside_its_name_takes_the_typed_name(
    dialog: playwright.Page,
) -> None:
    """The list keeps a tag holding the typed letters anywhere, so ticking
    it takes those letters too: left in the field, `ain` would be added as
    a tag of its own beside `gains` (Copilot's review of #77)."""
    dialog.fill("input.tag-names", "ain")
    dialog.dispatch_event("input.tag-names", "input")
    assert shown_tags(dialog) == ["gains"]

    dialog.check(".tag-picker input[value=gains]")

    assert dialog.input_value("input.tag-names") == ""
    assert shown_tags(dialog) == list(TAGS)


def test_a_ticked_tag_is_never_hidden(dialog: playwright.Page) -> None:
    dialog.check(".tag-picker input[value=bandpass]")

    dialog.fill("input.tag-names", "ga")
    dialog.dispatch_event("input.tag-names", "input")

    assert shown_tags(dialog) == ["bandpass", "gains"]
