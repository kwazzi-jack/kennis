"""Confluence, read through its REST API rather than its rendered page.

The rendered page of a Confluence Cloud space is the article wrapped in
the application: a cookie banner, reaction buttons, a chat panel, and
figures drawn by JavaScript as 1x1 placeholders. On tina it was also cut
off at the first figure (#87). The API's `export_view` is the article's
own HTML, every figure at its attachment address, and nothing else.

Cloud speaks REST v2 (`/wiki/api/v2/pages/<id>`); Server and Data Center
speak v1 (`/rest/api/content/<id>`), which Cloud also still answers. Two
readers, one per API version, so a note records which one it came
through.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from urllib.parse import parse_qs, urlparse

import httpx
from bs4 import Tag

from kennis.engine.corpus.pages.reading import (
    Declined,
    FetchedPage,
    PageRead,
    Reading,
)
from kennis.engine.corpus.pages.tidy import (
    as_markdown,
    maths_as_tex,
    parsed,
    remove_placeholder_images,
    resolve_addresses,
)

NAME: Final = "confluence"

# `.../wiki/spaces/<KEY>/pages/<id>[/<slug>]`, Cloud's page address, and
# `.../wiki/spaces/<KEY>[/overview]`, a space's home.
_CLOUD_PAGE: Final = re.compile(
    r"^(?P<wiki>.*?/wiki)/spaces/(?P<key>[^/]+)/pages/(?P<page>\d+)(?:/.*)?$"
)
_CLOUD_SPACE: Final = re.compile(
    r"^(?P<wiki>.*?/wiki)/spaces/(?P<key>[^/]+)(?:/overview)?/?$"
)
# Server's page address by identifier; `/display/<KEY>/<Title>` carries no
# identifier, and is recognised from the page's markup instead.
_SERVER_VIEW: Final = "/pages/viewpage.action"

# Fewer words than this in a page's body, and the page is taken for an
# index whose content is its children.
_INDEX_WORDS: Final = 40

_TIMEOUT_SECONDS: Final = 30

# Lists a page's children as (title, address), asked only of a page that
# looks like an index, so an ordinary page costs one request.
type _ChildLister = Callable[[], list[tuple[str, str]]]


@dataclass(frozen=True, slots=True)
class _Article:
    """One page's body as an API answered it."""

    title: str | None
    html: str


class ConfluenceCloud:
    """Cloud's pages and space homes, through REST v2."""

    @property
    def name(self) -> str:
        return NAME

    @property
    def version(self) -> str | None:
        return "rest/api/v2"

    def by_address(self, url: str, client: httpx.Client) -> Reading | None:
        parts = urlparse(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        page = _CLOUD_PAGE.match(parts.path)
        if page is not None:
            wiki = origin + page["wiki"]
            return self._read(client, wiki, page["key"], page["page"], url)
        space = _CLOUD_SPACE.match(parts.path)
        if space is None:
            return None
        wiki = origin + space["wiki"]
        answer = _get_json(client, f"{wiki}/api/v2/spaces", {"keys": space["key"]})
        if isinstance(answer, str):
            return Declined(self._refused(answer, f"space {space['key']}"))
        results = answer.get("results")
        home = (
            results[0].get("homepageId")
            if isinstance(results, list) and results and isinstance(results[0], dict)
            else None
        )
        if home is None:
            return Declined(self._refused("no home page", f"space {space['key']}"))
        return self._read(client, wiki, space["key"], str(home), url)

    def by_page(self, page: FetchedPage, client: httpx.Client) -> Reading | None:
        return None

    def _read(
        self, client: httpx.Client, wiki: str, key: str, page_id: str, url: str
    ) -> Reading:
        answer = _get_json(
            client, f"{wiki}/api/v2/pages/{page_id}", {"body-format": "export_view"}
        )
        if isinstance(answer, str):
            return Declined(self._refused(answer, f"page {page_id}"))
        article = _article_of(answer)
        if article is None:
            return Declined(self._refused("no export_view body", f"page {page_id}"))

        def children() -> list[tuple[str, str]]:
            listed = _get_json(client, f"{wiki}/api/v2/pages/{page_id}/children", None)
            if isinstance(listed, str):
                return []
            return [
                (title, f"{wiki}/spaces/{key}/pages/{child}")
                for child, title in _children_of(listed)
            ]

        return _page_read(article, url, children)

    def _refused(self, why: str, what: str) -> str:
        return (
            f"Confluence's {self.version} did not give {what} ({why}), "
            "so the page itself was read"
        )


class ConfluenceServer:
    """Server and Data Center pages, through REST v1: by the identifier in
    `viewpage.action?pageId=`, or by the `ajs-page-id` a page's markup
    carries, which is how `/display/<KEY>/<Title>` is recognised."""

    @property
    def name(self) -> str:
        return NAME

    @property
    def version(self) -> str | None:
        return "rest/api/content (v1)"

    def by_address(self, url: str, client: httpx.Client) -> Reading | None:
        parts = urlparse(url)
        if not parts.path.endswith(_SERVER_VIEW):
            return None
        identifiers = parse_qs(parts.query).get("pageId", [])
        if not identifiers or not identifiers[0].isdigit():
            return None
        site = f"{parts.scheme}://{parts.netloc}" + parts.path[: -len(_SERVER_VIEW)]
        return self._read(client, site, identifiers[0], url)

    def by_page(self, page: FetchedPage, client: httpx.Client) -> Reading | None:
        page_id = _meta(page, "ajs-page-id")
        if page_id is None or not page_id.isdigit():
            return None
        parts = urlparse(page.url)
        context = _meta(page, "ajs-context-path") or ""
        site = f"{parts.scheme}://{parts.netloc}{context}"
        return self._read(client, site, page_id, page.url)

    def _read(self, client: httpx.Client, site: str, page_id: str, url: str) -> Reading:
        # Built whole rather than from parameters: the comma is part of
        # the API's syntax and is sent as it is.
        answer = _get_json(
            client,
            f"{site}/rest/api/content/{page_id}?expand=body.export_view,version",
            None,
        )
        if isinstance(answer, str):
            return Declined(
                f"Confluence's {self.version} did not give page {page_id} "
                f"({answer}), so the page itself was read"
            )
        article = _article_of(answer)
        if article is None:
            return Declined(
                f"Confluence's {self.version} gave page {page_id} no "
                "export_view body, so the page itself was read"
            )

        def children() -> list[tuple[str, str]]:
            listed = _get_json(
                client, f"{site}/rest/api/content/{page_id}/child/page", None
            )
            if isinstance(listed, str):
                return []
            links = listed.get("_links")
            base = str(links.get("base", site)) if isinstance(links, dict) else site
            found: list[tuple[str, str]] = []
            results = listed.get("results")
            for child in results if isinstance(results, list) else []:
                if not isinstance(child, dict):
                    continue
                child_links = child.get("_links")
                web = (
                    child_links.get("webui") if isinstance(child_links, dict) else None
                )
                address = (
                    f"{base}{web}"
                    if isinstance(web, str)
                    else f"{site}/pages/viewpage.action?pageId={child.get('id')}"
                )
                found.append((str(child.get("title", child.get("id"))), address))
            return found

        return _page_read(article, url, children)


def _get_json(
    client: httpx.Client, url: str, params: dict[str, str] | None
) -> dict[str, object] | str:
    """The JSON object an API answered, or why there is none."""
    try:
        response = client.get(url, params=params, timeout=_TIMEOUT_SECONDS)
    except httpx.HTTPError as error:
        return str(error)
    if response.status_code != httpx.codes.OK:
        return f"it answered {response.status_code}"
    try:
        answer = response.json()
    except json.JSONDecodeError:
        return "it answered something other than JSON"
    if not isinstance(answer, dict):
        return "it answered something other than a JSON object"
    return answer


def _article_of(answer: dict[str, object]) -> _Article | None:
    body = answer.get("body")
    view = body.get("export_view") if isinstance(body, dict) else None
    value = view.get("value") if isinstance(view, dict) else None
    if not isinstance(value, str):
        return None
    title = answer.get("title")
    return _Article(title=title if isinstance(title, str) else None, html=value)


def _children_of(listed: dict[str, object]) -> list[tuple[str, str]]:
    """(identifier, title) of each child page REST v2 listed."""
    results = listed.get("results")
    found: list[tuple[str, str]] = []
    for child in results if isinstance(results, list) else []:
        if isinstance(child, dict) and child.get("id") is not None:
            found.append((str(child["id"]), str(child.get("title", child["id"]))))
    return found


def _page_read(
    article: _Article,
    url: str,
    children: _ChildLister,
) -> PageRead:
    document = parsed(article.html)
    placeholders = remove_placeholder_images(document)
    maths_as_tex(document)
    resolve_addresses(document, url)
    markdown = as_markdown(str(document))
    doubts: list[str] = []
    if placeholders:
        doubts.append(
            f"{placeholders} figures in the page's body were placeholders "
            "and are not in the note"
        )
    if len(markdown.split()) < _INDEX_WORDS:
        listed = children()
        if listed:
            lines = "\n".join(f"- [{title}]({address})" for title, address in listed)
            markdown = f"{markdown}\n## Child pages\n\n{lines}\n"
            doubts.append(
                f"the page is an index of {len(listed)} child pages, listed in "
                "the note with their addresses; their text is not in it, so "
                "add them as notes to hold it"
            )
    return PageRead(
        markdown=markdown,
        content=article.html.encode("utf-8"),
        title=article.title,
        doubts=tuple(doubts),
    )


def _meta(page: FetchedPage, name: str) -> str | None:
    found = page.document.find("meta", attrs={"name": name})
    if not isinstance(found, Tag):
        return None
    content = found.get("content")
    return content if isinstance(content, str) else None


__all__ = ["ConfluenceCloud", "ConfluenceServer"]
