"""The tag dialog (#50 item 4, #739 E; sketch `2026-12-06-one-menu`).

Both dialogs that take tags draw one picker: the tags in use to tick, each
with its colour and count; a field for new names, checked by the engine as
it is typed; a colour offered only for a name not in use; and the comment
beside them. A form is tested by posting the form the page drew.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from starlette.datastructures import FormData

from annotating import ANNOTATIONS, tagged
from kennis.context import existing_corpus
from kennis.engine.annotations import read_annotations
from kennis.engine.tags import TAG_COLOURS, colour_of
from kennis.gui.picking import names_posted
from kennis.gui.tagged import pane_tags
from kennis.links import link_to
from test_cli_tags import PAPER_ID, SOLVING, chunk_holding, indexed_paper, run
from test_gui_annotations import PAPER_PAGE, located
from test_gui_tags import opened, page_of


@pytest.fixture
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return indexed_paper(tmp_path, monkeypatch)


def dialog_address(corpus: Path) -> str:
    return f"/tags/add?link={link_to(PAPER_ID, chunk_holding(corpus, SOLVING))}"


def tag_form(client: TestClient, address: str) -> Tag:
    form = page_of(client, address).select_one("form.tag")
    assert form is not None
    return form


def posted(
    client: TestClient,
    form: Tag,
    *,
    ticked: tuple[str, ...] = (),
    typed: str = "",
    colour: str | None = None,
    comment: str | None = None,
    written: bool = True,
) -> str:
    """`form` as a reader posts it: the boxes ticked, the field typed in,
    a colour from the check's answer, and the comment box as left.

    `written` asserts the answer says the write was made, so a refusal
    after the tags were written (a colour refused, say) cannot pass as
    a success that merely changed nothing."""
    field = form.select_one("input[type=text].tag-names")
    assert field is not None
    name = str(field["name"])
    sent: dict[str, list[str]] = {}
    for hidden in form.select("input[type=hidden][name]"):
        sent.setdefault(str(hidden["name"]), []).append(str(hidden.get("value", "")))
    offered = {
        str(box["value"]) for box in form.select(f"input[type=checkbox][name={name}]")
    }
    assert set(ticked) <= offered, f"{ticked} not all offered in {offered}"
    sent[name] = [*ticked, typed]
    box = form.select_one("textarea[name=comment]")
    assert box is not None
    sent["comment"] = [box.get_text() if comment is None else comment]
    if colour is not None:
        sent["colour"] = [colour]
    answer = client.post(str(form["action"]), data=sent, headers={"HX-Request": "true"})
    assert answer.status_code == 200, answer.text
    said = BeautifulSoup(answer.text, "html.parser").select_one("p.role-added")
    assert (said is not None) == written, answer.text
    return answer.text


def checked(client: TestClient, form: Tag, typed: str) -> BeautifulSoup:
    """What the field's own request answers for `typed`."""
    field = form.select_one("input[type=text].tag-names")
    assert field is not None
    answer = client.get(str(field["hx-get"]), params={str(field["name"]): typed})
    assert answer.status_code == 200, answer.text
    return BeautifulSoup(answer.text, "html.parser")


def comment_on_paper(corpus: Path) -> str | None:
    (annotation,) = read_annotations(corpus / ANNOTATIONS).annotations
    return annotation.comment


def shown_colour(name: str) -> str:
    return next(tag.colour for tag in pane_tags(existing_corpus()) if tag.name == name)


# ---------------------------------------------------------------------------
# The list of tags in use


def test_the_dialog_lists_each_tag_in_use_with_its_colour_and_count(
    corpus: Path,
) -> None:
    run("tag", "to-read", PAPER_ID)
    run("tag", "zeta", PAPER_ID, "--colour", "teal")

    form = tag_form(opened(), dialog_address(corpus))
    rows = form.select(".tag-picker li")

    assert [row.select_one("input[type=checkbox]")["value"] for row in rows] == [
        "to-read",
        "zeta",
    ]
    assert [row.select_one(".count").get_text(strip=True) for row in rows] == [
        "1",
        "1",
    ]
    assert rows[1]["data-tag-colour"] == shown_colour("zeta") == "teal"
    assert form.select("datalist") == []


def test_ticking_a_tag_in_use_tags_with_it(corpus: Path) -> None:
    run("tag", "to-read", PAPER_ID)
    client = opened()

    posted(client, tag_form(client, dialog_address(corpus)), ticked=("to-read",))

    assert len(tagged(corpus)["to-read"]) == 2


def test_a_name_ticked_and_typed_is_written_once(corpus: Path) -> None:
    run("tag", "to-read", PAPER_ID)
    client = opened()

    answer = posted(
        client,
        tag_form(client, dialog_address(corpus)),
        ticked=("to-read",),
        typed="to-read, fresh",
    )

    assert "not a tag name" not in answer
    assert len(tagged(corpus)["to-read"]) == 2
    assert len(tagged(corpus)["fresh"]) == 1


def test_nothing_ticked_or_typed_is_refused(corpus: Path) -> None:
    client = opened()

    answer = posted(client, tag_form(client, dialog_address(corpus)), written=False)

    assert "no tag was named" in answer
    assert not (corpus / ANNOTATIONS).exists()


# ---------------------------------------------------------------------------
# Checked as typed


def test_the_field_asks_the_check_and_the_form_lends_it_nothing(
    corpus: Path,
) -> None:
    form = tag_form(opened(), dialog_address(corpus))
    field = form.select_one("input[type=text].tag-names")

    assert field is not None and field["hx-get"] == "/tags/check"
    assert field["hx-target"] == "#tag-check"
    assert "input changed" in str(field["hx-trigger"])
    # Inherited, the form's hx-disabled-elt disabled Save on every key (#430).
    assert form["hx-disinherit"] == "*"


def test_a_name_not_in_use_is_new_and_offered_a_colour(corpus: Path) -> None:
    run("tag", "to-read", PAPER_ID)
    client = opened()

    answer = checked(client, tag_form(client, dialog_address(corpus)), "to-read, fresh")

    assert [item.get_text(" ", strip=True) for item in answer.select(".tag-new")] == [
        "fresh"
    ]
    radios = [str(radio["value"]) for radio in answer.select("input[name=colour]")]
    assert radios == ["auto", *TAG_COLOURS]
    checked_radios = answer.select("input[name=colour][checked]")
    assert [str(radio["value"]) for radio in checked_radios] == ["auto"]


def test_names_all_in_use_are_offered_no_colour(corpus: Path) -> None:
    run("tag", "to-read", PAPER_ID)
    client = opened()

    answer = checked(client, tag_form(client, dialog_address(corpus)), "To-Read")

    assert answer.select(".tag-new") == []
    assert answer.select("input[name=colour]") == []


def test_a_refused_name_is_said_with_the_engine_s_words(corpus: Path) -> None:
    client = opened()

    answer = checked(
        client, tag_form(client, dialog_address(corpus)), "phase calibration"
    )

    (refusal,) = answer.select(".tag-refused")
    assert "not a tag name" in refusal.get_text()
    assert answer.select("input[name=colour]") == []


def test_a_refusal_quotes_the_name_without_the_space_after_its_comma(
    corpus: Path,
) -> None:
    client = opened()

    answer = checked(
        client, tag_form(client, dialog_address(corpus)), "fresh, phase calibration"
    )

    (refusal,) = answer.select(".tag-refused")
    assert refusal.get_text(strip=True).startswith("'phase calibration'")


def test_an_empty_field_is_answered_with_nothing(corpus: Path) -> None:
    client = opened()

    answer = checked(client, tag_form(client, dialog_address(corpus)), " , ")

    assert answer.get_text(strip=True) == ""


# ---------------------------------------------------------------------------
# The colour of a new tag


def test_a_new_tag_takes_the_colour_chosen(corpus: Path) -> None:
    client = opened()

    posted(
        client, tag_form(client, dialog_address(corpus)), typed="fresh", colour="teal"
    )

    assert shown_colour("fresh") == colour_of("fresh", {"fresh": "teal"})
    assert shown_colour("fresh") != colour_of("fresh", {})


def test_a_colour_never_recolours_a_tag_already_in_use(corpus: Path) -> None:
    run("tag", "to-read", PAPER_ID)
    before = shown_colour("to-read")
    # A fixture assumption: chosen equal to to-read's own colour, a
    # recolouring would change nothing anyone could see.
    assert before != "teal", "the fixture no longer exercises the case"
    client = opened()

    posted(
        client,
        tag_form(client, dialog_address(corpus)),
        typed="to-read, fresh",
        colour="teal",
    )

    assert shown_colour("to-read") == before
    assert shown_colour("fresh") == colour_of("fresh", {"fresh": "teal"})


def test_auto_leaves_a_new_tag_its_name_s_colour(corpus: Path) -> None:
    client = opened()

    posted(
        client, tag_form(client, dialog_address(corpus)), typed="fresh", colour="auto"
    )

    assert shown_colour("fresh") == colour_of("fresh", {})


# ---------------------------------------------------------------------------
# The comment


def test_the_comment_is_written_with_the_tags(corpus: Path) -> None:
    client = opened()

    posted(
        client,
        tag_form(client, dialog_address(corpus)),
        typed="to-check",
        comment="Equation 4 needs the sign convention.",
    )

    assert comment_on_paper(corpus) == "Equation 4 needs the sign convention."


def test_the_dialog_draws_the_passage_s_comment_to_edit(corpus: Path) -> None:
    client = opened()
    posted(
        client,
        tag_form(client, dialog_address(corpus)),
        typed="to-check",
        comment="First thought.",
    )

    box = tag_form(client, dialog_address(corpus)).select_one("textarea[name=comment]")

    assert box is not None and box.get_text() == "First thought."


def test_a_comment_changes_on_a_passage_already_carrying_the_tag(
    corpus: Path,
) -> None:
    client = opened()
    posted(client, tag_form(client, dialog_address(corpus)), typed="to-check")

    answer = posted(
        client,
        tag_form(client, dialog_address(corpus)),
        ticked=("to-check",),
        comment="Second thought.",
    )

    assert comment_on_paper(corpus) == "Second thought."
    assert "comment" in answer.lower()


def test_a_comment_left_as_drawn_is_kept(corpus: Path) -> None:
    client = opened()
    posted(
        client,
        tag_form(client, dialog_address(corpus)),
        typed="to-check",
        comment="Kept.",
    )

    posted(client, tag_form(client, dialog_address(corpus)), typed="another")

    assert comment_on_paper(corpus) == "Kept."


# ---------------------------------------------------------------------------
# The annotate dialog draws the same picker


def test_the_annotate_dialog_draws_the_same_picker(corpus: Path) -> None:
    run("tag", "to-read", PAPER_ID)
    client = opened()

    dialog = located(client, PAPER_PAGE, "gains were solved for")
    form = dialog.select_one("form.annotate")

    assert form is not None
    field = form.select_one("input[type=text].tag-names")
    assert field is not None and field["name"] == "tags"
    assert [
        str(box["value"]) for box in form.select(".tag-picker input[name=tags]")
    ] == ["to-read"]
    assert form["hx-disinherit"] == "*"


def test_a_tag_ticked_in_the_annotate_dialog_is_written(corpus: Path) -> None:
    run("tag", "to-read", PAPER_ID)
    client = opened()
    form = located(client, PAPER_PAGE, "gains were solved for").select_one(
        "form.annotate"
    )
    assert form is not None

    sent: dict[str, list[str]] = {}
    for hidden in form.select("input[type=hidden][name]"):
        sent.setdefault(str(hidden["name"]), []).append(str(hidden.get("value", "")))
    sent["tags"] = ["to-read", "fresh"]
    sent["comment"] = [""]
    sent["colour"] = ["blue"]
    answer = client.post(
        str(form["action"]),
        data=sent,
        headers={
            "HX-Request": "true",
            "HX-Current-URL": f"http://testserver{PAPER_PAGE}",
        },
    )

    assert answer.status_code == 200, answer.text
    assert len(tagged(corpus)["to-read"]) == 2
    assert len(tagged(corpus)["fresh"]) == 1
    assert shown_colour("fresh") == colour_of("fresh", {"fresh": "blue"})


def test_a_name_ticked_and_typed_is_one_name() -> None:
    form = FormData([("names", "to-read"), ("names", "To-Read, fresh, ,")])

    assert names_posted(form, "names") == ("to-read", "fresh")
