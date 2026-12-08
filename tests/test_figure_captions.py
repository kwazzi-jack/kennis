"""A figure's caption is marked where it is drawn, so the stylesheet can
centre it under its figure (Brian, 2026-12-03, #738).

The corpus has two layouts, both seen in Brian's literature: the caption
is the paragraph after one holding only the image (arXiv's HTML, some of
MinerU's), or it follows the image in the same paragraph after a line
break (MinerU's `![](x.jpg)  ` then `Fig. 1. ...`). Marking adds markup
and never changes a word. The expectations are written by hand (#373).
"""

from __future__ import annotations

import pytest
from bs4 import BeautifulSoup, Tag

from kennis.render.html import passage_html, to_html

LOCAL = "![](fdcf2a315564231c.jpg)"
REMOTE = "![Refer to caption](https://arxiv.org/html/2006.09661v1/cat_video.png)"
LACKING = "![Refer to caption](https://arxiv.org/html/1812.06162)"
CAPTIONS = [
    "Figure 2: Example frames from fitting a video with siren and ReLU-MLPs.",
    "Fig. 1. Mean ESR, PAS, NAS, and Final Score per system across 14 tasks.",
    "FIGURE 3. The critical batch size as training proceeds.",
]


def captions_of(markdown: str) -> list[Tag]:
    page = BeautifulSoup(to_html(markdown), "html.parser")
    return page.select(".figure-caption")


@pytest.mark.parametrize("image", [LOCAL, REMOTE, LACKING])
@pytest.mark.parametrize("caption", CAPTIONS)
def test_the_paragraph_after_an_image_is_its_caption(image: str, caption: str):
    (marked,) = captions_of(f"Before.\n\n{image}\n\n{caption}\n\nAfter.\n")

    assert marked.name == "p"
    assert marked.get_text() == caption


@pytest.mark.parametrize("caption", CAPTIONS)
def test_a_caption_after_a_line_break_in_the_image_s_paragraph(caption: str):
    (marked,) = captions_of(f"Before.\n\n{LOCAL}  \n{caption}\n\nAfter.\n")

    assert marked.name == "span"
    assert marked.get_text() == caption
    assert marked.find_parent("p") is not None


def test_a_caption_with_maths_keeps_its_maths():
    caption = "Fig. $8$, the corner plot from trial 3."
    (marked,) = captions_of(f"{LOCAL}\n\n{caption}\n")

    assert marked.select(".math")
    assert "corner plot from trial 3." in marked.get_text()


@pytest.mark.parametrize(
    "markdown",
    [
        # Not a caption's first word.
        f"{LOCAL}\n\nThe frames show the whiskers.\n",
        # "Figure" without the space or punctuation a caption has.
        f"{LOCAL}\n\nFigures are kept beside the text.\n",
        # No image before it.
        "Before.\n\nFigure 2: frames from a video.\n",
        # The image sits in running text, so the next paragraph is not its.
        f"Some text {LOCAL} in a sentence.\n\nFigure 2: frames.\n",
        # Same paragraph, but the text after the break is not a caption.
        f"{LOCAL}  \nThe frames show the whiskers.\n",
    ],
)
def test_nothing_else_is_marked(markdown: str):
    assert captions_of(markdown) == []


def test_marking_changes_no_word():
    markdown = (
        f"Before.\n\n{LOCAL}\n\n{CAPTIONS[0]}\n\n{LOCAL}  \n{CAPTIONS[1]}\n\nAfter.\n"
    )
    page = BeautifulSoup(to_html(markdown), "html.parser")

    words = page.get_text(" ").split()
    for caption in CAPTIONS[:2]:
        for word in caption.split():
            assert word in words
    assert len(page.select(".figure-caption")) == 2
    # One top-level block per paragraph, as before: chunk marks and the
    # annotation's blocks address these.
    assert len(page.find_all("p", recursive=False)) == 5


def test_a_search_passage_marks_its_caption_too():
    drawn = passage_html(f"{LOCAL}\n\n{CAPTIONS[0]}\n", terms=(), fits=10)

    page = BeautifulSoup(drawn.lead + drawn.body, "html.parser")
    assert len(page.select(".figure-caption")) == 1
