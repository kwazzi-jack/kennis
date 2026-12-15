"""Readers for web pages, tried in order (GitHub #87, concern #768).

**To read a new platform**, write a module with a class that satisfies
`reading.PageReader` - a `name`, the `version` of the API or library it
depends on, and `by_address` and `by_page`, either answering `None` for
"not mine" - and add an instance to `READERS` below, before `Article`.
Recognise the platform by the shape of its addresses or by what its pages
say about themselves, never by a host name.

`READERS` is in the order each is asked. An address is offered to every
reader's `by_address` before anything is downloaded; a fetched HTML page
then to every `by_page`. `Article` and then `WholePage` come last, and
`WholePage` always answers, so every page is read somehow.
"""

from __future__ import annotations

from typing import Final

from kennis.engine.corpus.pages.articles import Article, WholePage
from kennis.engine.corpus.pages.confluence import ConfluenceCloud, ConfluenceServer
from kennis.engine.corpus.pages.forges import ForgeFile
from kennis.engine.corpus.pages.guard import is_script_shell
from kennis.engine.corpus.pages.landing import LandingPage
from kennis.engine.corpus.pages.mediawiki import MediaWiki
from kennis.engine.corpus.pages.reading import (
    Declined,
    FetchedPage,
    FollowLink,
    PageRead,
    PageReader,
    Reading,
)

READERS: Final[tuple[PageReader, ...]] = (
    ConfluenceCloud(),
    ConfluenceServer(),
    MediaWiki(),
    ForgeFile(),
    LandingPage(),
    Article(),
    WholePage(),
)

__all__ = [
    "READERS",
    "Declined",
    "FetchedPage",
    "FollowLink",
    "PageRead",
    "PageReader",
    "Reading",
    "is_script_shell",
]
