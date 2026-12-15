"""What a reader of web pages is, and what it can answer.

**A reader recognises its platform; it does not know its hosts.** A
Confluence page is recognised by `/wiki/spaces/<KEY>/pages/<id>` or by the
`ajs-page-id` its markup carries, a MediaWiki page by its `generator`
meta tag, a forge's file page by `/blob/`: so a self-hosted Confluence, an
institutional wiki or a company's GitLab is read as well as the public one,
and no list of sites has to be kept.

**Two chances to claim an address.** `by_address` runs before anything is
downloaded, for a platform whose address alone says what it is - the
Confluence reader then asks its API and the 1.9 MB page is never fetched.
`by_page` runs on the page once it has been fetched, for a platform only
its markup reveals. Either may answer `None`: not mine.

**Every reader names what it depends on.** `name` is written to a note's
`source.reader`, and `version` - the API version it speaks, or the library
version it calls - to `source.reader_version`, so a note says which
interface produced it and a change of interface can find the notes it
touched (Brian, 2026-12-15).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import httpx
from bs4 import BeautifulSoup


@dataclass(frozen=True, slots=True)
class FetchedPage:
    """An HTML page as it arrived: `url` is where it ended up, after any
    redirect, which is what its relative links are relative to."""

    url: str
    content: bytes
    text: str
    document: BeautifulSoup


@dataclass(frozen=True, slots=True)
class PageRead:
    """A reader's answer: the page as markdown.

    `content` is the bytes the markdown was made from - an API's body, not
    the page's, whose correlation ids and expiring tokens change on every
    request - and is what the note's digest is taken of and what is kept
    when originals are. `title` is the platform's own title for the page,
    where it has one. `doubts` are what the reader saw that suggests the
    markdown is not the whole document, each a sentence.
    """

    markdown: str
    content: bytes
    title: str | None = None
    doubts: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FollowLink:
    """The page stands for a document elsewhere: read `url` instead.

    `url` is followed once - a document it leads to is not itself followed
    - and the note keeps the first address as its origin, since that is
    what was asked for and what a sync fetches again.
    """

    url: str


@dataclass(frozen=True, slots=True)
class Declined:
    """The platform was recognised but would not answer: an API refusing a
    private page, say. The page is then read some other way, and `reason`
    becomes a doubt, naming the interface that was tried."""

    reason: str


type Reading = PageRead | FollowLink | Declined


class PageReader(Protocol):
    """One platform's way of reading a page. See the module docstring."""

    @property
    def name(self) -> str: ...

    @property
    def version(self) -> str | None: ...

    def by_address(self, url: str, client: httpx.Client) -> Reading | None: ...

    def by_page(self, page: FetchedPage, client: httpx.Client) -> Reading | None: ...


__all__ = [
    "Declined",
    "FetchedPage",
    "FollowLink",
    "PageRead",
    "PageReader",
    "Reading",
]
