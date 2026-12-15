"""A landing page - a DOI's, a repository's, a journal's - read as the
document it stands for.

Two signs, strongest first. A page that names its PDF in
`citation_pdf_url` (the Highwire Press tags journals, Zenodo and DSpace
repositories write for indexers) says outright which file it stands for.
Otherwise a short page with exactly one link to a document kennis
converts is taken to be that document's landing page: the SARAO
repository's page for the RFI at u=0 report is an abstract and a download
table with one PDF (#87). A long page with one PDF is a page that cites a
PDF, and is left alone.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Final
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import Tag

from kennis.engine.corpus.pages.reading import FetchedPage, FollowLink, Reading
from kennis.engine.corpus.pages.tidy import visible_text

# The documents kennis converts, by the suffix their address ends in.
_DOCUMENT_SUFFIXES: Final = frozenset({".pdf", ".docx", ".pptx", ".xlsx"})

# More words than this and the page is a document of its own. The SARAO
# landing page is about 230 words, most of them its abstract.
_LANDING_WORDS: Final = 400


class LandingPage:
    @property
    def name(self) -> str:
        return "landing-page"

    @property
    def version(self) -> str | None:
        return None

    def by_address(self, url: str, client: httpx.Client) -> Reading | None:
        return None

    def by_page(self, page: FetchedPage, client: httpx.Client) -> Reading | None:
        named = page.document.find("meta", attrs={"name": "citation_pdf_url"})
        if isinstance(named, Tag):
            address = named.get("content")
            if isinstance(address, str) and address.strip():
                return FollowLink(url=urljoin(page.url, address.strip()))
        if len(visible_text(page.document).split()) > _LANDING_WORDS:
            return None
        documents: list[str] = []
        for anchor in page.document.find_all("a", href=True):
            address = urljoin(page.url, str(anchor["href"]).strip())
            suffix = PurePosixPath(urlparse(address).path).suffix.lower()
            if suffix in _DOCUMENT_SUFFIXES and address not in documents:
                documents.append(address)
        if len(documents) != 1:
            return None
        return FollowLink(url=documents[0])


__all__ = ["LandingPage"]
