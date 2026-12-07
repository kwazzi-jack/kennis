"""A tagged passage can carry a comment (#50 item 4, #739 E).

`with_tags` and `change_tags` take one: None leaves the annotation's
comment as it is, a string sets it, and an empty string clears it. The
command line has `kennis tag --comment`, as the window's tag dialog has
its comment box.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from annotating import ANNOTATIONS
from kennis.citing import CiteRequest
from kennis.context import existing_corpus
from kennis.engine.annotations import AnnotationStore, read_annotations, with_tags
from kennis.tagging import annotation_on, change_tags
from test_cli_tags import PAPER_ID, SOLVING, chunk_holding, indexed_paper, run


@pytest.fixture
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return indexed_paper(tmp_path, monkeypatch)


def comments(corpus: Path) -> list[str | None]:
    return [
        annotation.comment
        for annotation in read_annotations(corpus / ANNOTATIONS).annotations
    ]


EMPTY = AnnotationStore(annotations=())


def test_with_tags_sets_a_comment_on_a_new_annotation() -> None:
    store, added = with_tags(EMPTY, "doc", None, ("a",), comment="why")

    assert added == ("a",)
    assert store.annotations[0].comment == "why"


def test_with_tags_and_no_comment_leaves_the_one_there() -> None:
    store, _ = with_tags(EMPTY, "doc", None, ("a",), comment="kept")
    store, _ = with_tags(store, "doc", None, ("b",))

    (annotation,) = store.annotations
    assert annotation.tags == ("a", "b")
    assert annotation.comment == "kept"


def test_an_empty_comment_clears_it() -> None:
    store, _ = with_tags(EMPTY, "doc", None, ("a",), comment="gone")
    store, _ = with_tags(store, "doc", None, ("a",), comment="")

    (annotation,) = store.annotations
    assert annotation.comment is None


def test_a_comment_changes_where_no_tag_is_added() -> None:
    store, _ = with_tags(EMPTY, "doc", None, ("a",))
    changed, added = with_tags(store, "doc", None, ("a",), comment="later")

    assert added == ()
    assert changed.annotations[0].comment == "later"


def test_change_tags_reports_whether_the_comment_changed(corpus: Path) -> None:
    context = existing_corpus()
    request = CiteRequest(handle=PAPER_ID, chunk=None)

    first = change_tags(context, [request], ["a"], remove=False, comment="one")
    again = change_tags(context, [request], ["a"], remove=False, comment="one")
    other = change_tags(context, [request], ["a"], remove=False, comment="two")

    assert [first.changes[0].commented, again.changes[0].commented] == [True, False]
    assert other.changes[0].commented
    assert comments(corpus) == ["two"]


def test_annotation_on_finds_the_passage_s_annotation(corpus: Path) -> None:
    context = existing_corpus()
    chunk = chunk_holding(corpus, SOLVING)
    request = CiteRequest(handle=PAPER_ID, chunk=chunk)
    assert annotation_on(context, request) is None

    change_tags(context, [request], ["a"], remove=False, comment="here")

    found = annotation_on(context, request)
    assert found is not None and found.comment == "here"
    assert annotation_on(context, CiteRequest(handle=PAPER_ID, chunk=None)) is None


def test_kennis_tag_takes_a_comment(corpus: Path) -> None:
    output = run("tag", "to-check", PAPER_ID, "--comment", "Read section 3 first.")

    assert comments(corpus) == ["Read section 3 first."]
    assert "comment" in output.lower()


def test_kennis_tag_without_a_comment_keeps_the_one_there(corpus: Path) -> None:
    run("tag", "to-check", PAPER_ID, "--comment", "Kept.")
    run("tag", "another", PAPER_ID)

    assert comments(corpus) == ["Kept."]
