"""Any other page: its article, found by trafilatura, or failing that the
whole page.

trafilatura finds the main text of a page it has never seen - navigation,
banners in ordinary `<div>`s, footers and sidebars left behind - which a
fixed list of chrome tags cannot. It runs offline on HTML kennis fetched;
it is never given an address to fetch itself. Two things it does that a
note does not want are undone first: it drops a `<figcaption>`, so
captions are made paragraphs, and it keeps MathML as markup, so formulas
are made TeX.

When it finds nothing, or much less than the page shows, the whole page
is converted as before and the guard says what it sees.
"""

from __future__ import annotations

import re
import warnings
from collections.abc import Callable
from importlib.metadata import version as installed_version
from typing import Final

import httpx
from bs4 import BeautifulSoup

from kennis.engine.corpus.pages.guard import doubts_about
from kennis.engine.corpus.pages.reading import FetchedPage, PageRead, Reading
from kennis.engine.corpus.pages.tidy import (
    captions_as_paragraphs,
    maths_as_tex,
    parsed,
    remove_chrome,
    remove_permalinks,
    remove_placeholder_images,
    resolve_addresses,
    visible_text,
    whole_page_markdown,
)

# Below this share of the page's words, the article trafilatura found is
# taken to be a fragment of the page rather than its text. Pages shorter
# than `_SMALL_PAGE_WORDS` are not judged at all: a short page's chrome is
# a large share of it.
_LEAST_SHARE: Final = 0.25
_SMALL_PAGE_WORDS: Final = 150

_HEADING_LINE: Final = re.compile(r"^#{1,6} ", re.MULTILINE)


class Article:
    @property
    def name(self) -> str:
        return "article"

    @property
    def version(self) -> str | None:
        return f"trafilatura {installed_version('trafilatura')}"

    def by_address(self, url: str, client: httpx.Client) -> Reading | None:
        return None

    def by_page(self, page: FetchedPage, client: httpx.Client) -> Reading | None:
        extract = _extractor()
        document = parsed(str(page.document))
        placeholders = remove_placeholder_images(document)
        captions_as_paragraphs(document)
        remove_permalinks(document)
        maths_as_tex(document)
        resolve_addresses(document, page.url)
        extracted = extract(
            str(document),
            url=page.url,
            output_format="markdown",
            include_links=True,
            include_images=True,
            include_tables=True,
            include_comments=False,
        )
        if not extracted or not extracted.strip():
            return None
        page_words = len(visible_text(page.document).split())
        if (
            page_words >= _SMALL_PAGE_WORDS
            and len(extracted.split()) < _LEAST_SHARE * page_words
        ):
            return None
        if _has_headings(page.document) and not _HEADING_LINE.search(extracted):
            # Its fallback for a page it finds no article in returns plain
            # text, structure lost; the whole page keeps the headings.
            return None
        markdown = extracted.strip() + "\n"
        return PageRead(
            markdown=markdown,
            content=page.content,
            doubts=doubts_about(page.document, markdown, placeholders=placeholders),
        )


def _has_headings(document: BeautifulSoup) -> bool:
    copy = parsed(str(document.body or document))
    remove_chrome(copy)
    return copy.find(["h1", "h2", "h3"]) is not None


def _extractor() -> Callable[..., str | None]:
    """trafilatura's `extract`, imported without its downloader's warning.

    Importing the package imports its downloader, whose urllib3 warns that
    SOCKS support needs PySocks whenever a SOCKS proxy is configured.
    kennis never lets trafilatura download anything - it is handed HTML
    kennis fetched - so the warning is about code that does not run.
    """
    from urllib3.exceptions import DependencyWarning

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DependencyWarning)
        from trafilatura import extract
    return extract


class WholePage:
    """The last reader: the page less its chrome tags, whatever it is."""

    @property
    def name(self) -> str:
        return "page"

    @property
    def version(self) -> str | None:
        return None

    def by_address(self, url: str, client: httpx.Client) -> Reading | None:
        return None

    def by_page(self, page: FetchedPage, client: httpx.Client) -> Reading | None:
        document = parsed(str(page.document))
        placeholders = remove_placeholder_images(document)
        markdown = whole_page_markdown(document, page.url)
        return PageRead(
            markdown=markdown,
            content=page.content,
            doubts=doubts_about(page.document, markdown, placeholders=placeholders),
        )


__all__ = ["Article", "WholePage"]
