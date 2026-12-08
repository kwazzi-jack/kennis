"""A figure arXiv's own HTML lacks is drawn as a blank square that says
so, and nothing is fetched for it (Brian, 2026-12-02, #738).

LaTeXML writes a figure it could not convert as `<img src="">`, and the
converter resolved that empty address to the paper's page, so the stored
link is `https://arxiv.org/html/<id>` with nothing after it. Asking for it
fetches the page, which is not an image, and the reader was told kennis
could not load the figure. The fault is arXiv's rendering, and the page
says that instead. The expectations are written by hand (#373).
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

import pytest
from bs4 import BeautifulSoup, Tag

from kennis.render.html import (
    IMAGE_NOT_IN_ARXIV_HTML,
    passage_html,
    to_html,
)

REPOSITORY = Path(__file__).resolve().parent.parent
KNOWN_ISSUES = "reference/known-issues.md"
# Written by hand (#373): the words a reader sees, and where the link goes.
SHORT = "Missing from arXiv's HTML"
LINK_LABEL = "Known issue"
DOCS_HOST = "kwazzi-jack.github.io"

LACKING = [
    "https://arxiv.org/html/1812.06162",
    "https://arxiv.org/html/1812.06162v1",
    "https://arxiv.org/html/1812.06162v2/",
    "https://www.arxiv.org/html/2409.19750",
]
REAL = "https://arxiv.org/html/1812.06162v1/figures/Misc/basic-scaling.png"


def figure(address: str) -> str:
    return f"Before.\n\n![Refer to caption]({address})\n\nAfter.\n"


def absent_of(rendered: str) -> list[Tag]:
    return BeautifulSoup(rendered, "html.parser").select("span.figure-absent")


@pytest.mark.parametrize("address", LACKING)
def test_a_figure_arxiv_s_html_lacks_is_a_box_with_a_missing_image_icon(address: str):
    """No words are needed to see the figure is missing: the box holds an
    icon of a struck-through picture. A short phrase and a link to the
    known issue say why; the full sentence is the box's name, for a
    screen reader and on hover (Brian, 2026-12-03)."""
    page = BeautifulSoup(to_html(figure(address)), "html.parser")

    (absent,) = page.select("span.figure-absent")
    (box,) = absent.select("span.figure-absent-box")
    assert box.select("span.figure-absent-icon")
    # The words are inside the box, under the icon (Brian, 2026-12-03).
    assert SHORT in box.get_text()
    assert box.select("a")
    assert IMAGE_NOT_IN_ARXIV_HTML not in absent.get_text()
    # arXiv's alt text joins the box's name rather than the page.
    (named,) = absent.select('[role="img"]')
    for name in (named.get("title"), named.get("aria-label")):
        assert IMAGE_NOT_IN_ARXIV_HTML in str(name)
        assert "Refer to caption" in str(name)
    assert "Refer to caption" not in absent.get_text()
    assert page.select("img") == []


@pytest.mark.parametrize("address", LACKING)
def test_its_link_opens_the_known_issue_outside_the_window(address: str):
    page = BeautifulSoup(to_html(figure(address)), "html.parser")

    (link,) = page.select("span.figure-absent a")
    assert link.get_text(strip=True) == LINK_LABEL
    assert link.get("target") == "_blank"
    # BeautifulSoup reads `rel` as a list, since it holds several values.
    assert set(link.get("rel") or []) >= {"noopener", "noreferrer"}
    parsed = urlparse(str(link.get("href")))
    assert (parsed.scheme, parsed.hostname) == ("https", DOCS_HOST)
    assert parsed.path == "/kennis/reference/known-issues/"
    assert parsed.fragment


def test_the_link_names_an_anchor_the_known_issues_page_declares():
    """A renamed heading would leave the link pointing at the page's top;
    the anchor is declared explicitly, so the test reads the declaration."""
    page = BeautifulSoup(to_html(figure(LACKING[0])), "html.parser")
    (link,) = page.select("span.figure-absent a")
    anchor = urlparse(str(link.get("href"))).fragment

    declared = re.findall(
        r"\{#([a-z0-9-]+)\}", (REPOSITORY / "docs" / KNOWN_ISSUES).read_text()
    )
    assert anchor in declared


def test_the_known_issues_page_is_in_the_docs_and_the_readme():
    assert KNOWN_ISSUES in (REPOSITORY / "mkdocs.yml").read_text()
    readme = (REPOSITORY / "README.md").read_text()
    assert "reference/known-issues" in readme


@pytest.mark.parametrize("address", LACKING)
def test_it_is_never_fetched_even_when_figures_are_loaded(address: str):
    """Not from a reader's decision to load, and not from a trusted host:
    the address is a page, so there is nothing an image could be."""
    for rendered in (
        to_html(figure(address), load_remote_images=True),
        to_html(figure(address), trusted_hosts=frozenset({"arxiv.org"})),
    ):
        page = BeautifulSoup(rendered, "html.parser")
        assert page.select("img") == []
        assert len(page.select("span.figure-absent")) == 1


def test_a_search_passage_says_so_too():
    drawn = passage_html(figure(LACKING[0]), terms=(), fits=10)

    assert len(absent_of(drawn.lead + drawn.body)) == 1


def test_a_real_arxiv_figure_is_still_drawn():
    page = BeautifulSoup(to_html(figure(REAL), load_remote_images=True), "html.parser")

    assert absent_of(str(page)) == []
    (image,) = page.select("span.figure-frame img")
    assert image.get("src") == REAL


@pytest.mark.parametrize(
    "address",
    [
        "https://arxiv.org/abs/1812.06162",
        "https://example.org/html/1812.06162",
        "http://arxiv.org/html/1812.06162",
    ],
)
def test_only_an_arxiv_html_page_is_read_as_a_lacking_figure(address: str):
    assert absent_of(to_html(figure(address), load_remote_images=True)) == []
