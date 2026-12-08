"""A tag's page draws its entries as cards (Brian, 2026-12-02, #739 D,
closing #646; sketch `2026-12-06-one-menu`).

#646 found three defects: a passage opening with a table quoted as raw
pipes and TeX untypeset, Remove running over a long title, and a tag chip
broken at its hyphen. Each entry is now drawn as a search hit is: its
collection's colour, the title, the passage rendered by the one renderer,
Open and Remove from this tag in the head, the rest in the one menu.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from bs4 import BeautifulSoup, Tag

from annotating import tagged
from kennis.context import existing_corpus
from kennis.engine.corpus.collection import Collection
from kennis.gui import words
from test_cli_tags import PAPER_ID, SOLVING, chunk_holding, indexed_paper, run
from test_gui_tags import opened, page_of

TABLE_NOTE = (
    "| Antenna | Gain |\n"
    "| --- | --- |\n"
    "| one | $g_1 = 0.9$ |\n"
    "| two | $g_2 = 1.1$ |\n\n"
    "The gains $g_p$ drift slowly over a track.\n"
)


@pytest.fixture
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return indexed_paper(tmp_path, monkeypatch)


def note_id(title_words: str) -> str:
    held = Collection(root=existing_corpus().corpus_root, name="notes").contents()
    return next(
        document.id
        for document in held.documents
        if title_words in document.body or title_words in document.frontmatter.title
    )


@pytest.fixture
def table_note(corpus: Path) -> str:
    run("remember", TABLE_NOTE)
    run("corpus", "index")
    identifier = note_id("Antenna | Gain")
    run("tag", "gains", f"id={identifier}", "chunk=0")
    return identifier


def cards(page: BeautifulSoup) -> list[Tag]:
    return page.select("li.tagged")


def test_a_passage_opening_with_a_table_is_drawn_as_a_table(
    corpus: Path, table_note: str
) -> None:
    (card,) = cards(page_of(opened(), "/tags?tag=gains"))
    passage = card.select_one(".tagged-passage")

    assert passage is not None
    assert passage.find("table") is not None
    assert "| ---" not in passage.get_text()


def test_its_tex_is_handed_to_the_typesetter_not_shown_raw(
    corpus: Path, table_note: str
) -> None:
    (card,) = cards(page_of(opened(), "/tags?tag=gains"))
    passage = card.select_one(".tagged-passage")
    assert passage is not None

    maths = passage.select(".math")
    assert [span.get_text() for span in maths][:2] == ["g_1 = 0.9", "g_2 = 1.1"]
    assert "$g_1" not in passage.get_text()


def test_an_entry_is_a_card_in_its_collection_s_colour(corpus: Path) -> None:
    run(
        "tag",
        "calibration",
        f"id={PAPER_ID}",
        f"chunk={chunk_holding(corpus, SOLVING)}",
    )

    (card,) = cards(page_of(opened(), "/tags?tag=calibration"))

    assert card["data-collection"] == "literature"
    head = card.select_one(".tagged-head")
    assert head is not None and head.has_attr("data-menu-host")


def test_the_head_shows_open_and_remove_and_the_menu_holds_the_rest(
    corpus: Path,
) -> None:
    run(
        "tag",
        "calibration",
        f"id={PAPER_ID}",
        f"chunk={chunk_holding(corpus, SOLVING)}",
    )

    (card,) = cards(page_of(opened(), "/tags?tag=calibration"))
    shown = card.select(".tagged-actions > a, .tagged-actions > form > button")
    menu = card.select_one(".tagged-actions details.menu")
    assert menu is not None
    head = menu.select_one(".menu-head")
    entries = [entry.get_text(strip=True) for entry in menu.select(".item")]

    assert [control.get("aria-label") for control in shown] == [
        words.OPEN_AT_PASSAGE,
        words.remove_tag_from(
            "calibration", "Revisiting the radio interferometer measurement equation"
        ),
    ]
    assert head is not None and "measurement equation" in head.get_text()
    assert entries == [
        words.OPEN_AT_PASSAGE,
        words.EDIT_THIS_ANNOTATION,
        words.REMOVE_TAG,
    ]


def test_removing_from_the_menu_untags(corpus: Path) -> None:
    run(
        "tag",
        "calibration",
        f"id={PAPER_ID}",
        f"chunk={chunk_holding(corpus, SOLVING)}",
    )
    client = opened()
    (card,) = cards(page_of(client, "/tags?tag=calibration"))
    form = card.select_one("details.menu form.untag")
    assert form is not None
    # The entry is the form's button, as the reader presses it.
    entry = form.select_one("button[type=submit].item")
    assert entry is not None and entry.get_text(strip=True) == words.REMOVE_TAG

    sent = {
        str(field["name"]): str(field.get("value", ""))
        for field in form.select("input[name]")
    }
    answer = client.post(str(form["action"]), data=sent)

    assert answer.status_code == 303
    assert tagged(corpus) == {}


def test_a_document_no_longer_held_has_no_way_in_and_can_still_be_removed(
    corpus: Path,
) -> None:
    run("tag", "calibration", PAPER_ID)
    # Deleted by hand and not indexed: an index build puts a hand deletion
    # back before it builds.
    (corpus / "literature" / "smirnov.md").unlink()

    (card,) = cards(page_of(opened(), "/tags?tag=calibration"))

    assert card.select(".tagged-actions > a") == []
    assert card.select_one(".tagged-actions form.untag button") is not None
