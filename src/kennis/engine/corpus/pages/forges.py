"""A file shown on a forge - GitHub, GitLab, Gitea, Forgejo - read as the
raw file rather than as the page that frames it.

The page is the forge's application around a rendered copy; the raw file
is the markdown, or the PDF, itself. Each forge's address for a file
page has a fixed shape, and the raw file sits at the same host under a
sibling path, so a self-hosted GitLab or a company's GitHub Enterprise is
read as github.com is. An address that only looks like a forge's is
harmless: its raw address is not found, and the page is read instead.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlparse, urlunparse

import httpx

from kennis.engine.corpus.pages.reading import FetchedPage, FollowLink, Reading


@dataclass(frozen=True, slots=True)
class _RawRule:
    """How one forge's file-page path becomes its raw path."""

    forge: str
    page: re.Pattern[str]
    raw: str


# Tried in order; GitLab's `/-/` first, since its paths also have an
# owner and a repository before the `blob`.
_RULES: Final = (
    _RawRule(
        "GitLab",
        re.compile(r"^(?P<project>/.+?)/-/blob/(?P<rest>.+)$"),
        r"\g<project>/-/raw/\g<rest>",
    ),
    _RawRule(
        "GitHub",
        re.compile(r"^/(?P<owner>[^/]+)/(?P<repo>[^/]+)/blob/(?P<rest>.+)$"),
        r"/\g<owner>/\g<repo>/raw/\g<rest>",
    ),
    _RawRule(
        "Gitea and Forgejo",
        re.compile(
            r"^/(?P<owner>[^/]+)/(?P<repo>[^/]+)/src/"
            r"(?P<kind>branch|tag|commit)/(?P<rest>.+)$"
        ),
        r"/\g<owner>/\g<repo>/raw/\g<kind>/\g<rest>",
    ),
)


class ForgeFile:
    @property
    def name(self) -> str:
        return "forge-file"

    @property
    def version(self) -> str | None:
        # A file at an address, not an API.
        return None

    def by_address(self, url: str, client: httpx.Client) -> Reading | None:
        parts = urlparse(url)
        for rule in _RULES:
            if rule.page.match(parts.path):
                raw = rule.page.sub(rule.raw, parts.path)
                return FollowLink(url=urlunparse(parts._replace(path=raw)))
        return None

    def by_page(self, page: FetchedPage, client: httpx.Client) -> Reading | None:
        return None


__all__ = ["ForgeFile"]
