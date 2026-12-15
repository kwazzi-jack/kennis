"""MediaWiki - Wikipedia and the institutional wikis built on it - read
through its Action API's `parse`.

The rendered page carries the site's navigation, edit links and a
formula as both MathML and an image; `parse` answers the article alone,
and every formula still carries the TeX it was written in. A wiki is
recognised by the `generator` meta tag MediaWiki writes on every page, and
its API is the address the page's `EditURI` link names, so a wiki under
any host or path is found the same way.
"""

from __future__ import annotations

import json
import re
from typing import Final

import httpx
from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString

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
    resolve_addresses,
)

# The page's own name, as the page's configuration script states it.
_PAGE_NAME: Final = re.compile(r'"wgPageName"\s*:\s*("(?:[^"\\]|\\.)*")')

# A formula in wikitext: `<math>` with any attributes, or `<chem>`.
_SOURCE_FORMULA: Final = re.compile(
    r"<math(?:\s[^>]*)?>(?P<tex>.*?)</math>|<chem>(?P<chemistry>.*?)</chem>", re.S
)

# Parts of an article's HTML that are the wiki's furniture, not its text.
_FURNITURE: Final = (
    ".mw-editsection",
    ".navbox",
    ".vertical-navbox",
    ".mw-empty-elt",
    ".noprint",
    "style",
)

_TIMEOUT_SECONDS: Final = 30


class MediaWiki:
    @property
    def name(self) -> str:
        return "mediawiki"

    @property
    def version(self) -> str | None:
        return "api.php action=parse, formatversion 2"

    def by_address(self, url: str, client: httpx.Client) -> Reading | None:
        return None

    def by_page(self, page: FetchedPage, client: httpx.Client) -> Reading | None:
        generator = page.document.find("meta", attrs={"name": "generator"})
        if not isinstance(generator, Tag):
            return None
        if not str(generator.get("content", "")).startswith("MediaWiki"):
            return None
        endpoint = _api_of(page)
        name = _page_name(page.text)
        if endpoint is None or name is None:
            return None
        try:
            response = client.get(
                endpoint,
                params={
                    "action": "parse",
                    "page": name,
                    "prop": "text|displaytitle|revid|wikitext",
                    "format": "json",
                    "formatversion": "2",
                    "disableeditsection": "1",
                    "redirects": "1",
                    "disabletoc": "1",
                },
                timeout=_TIMEOUT_SECONDS,
            )
            answer = response.json() if response.status_code == httpx.codes.OK else None
        except (httpx.HTTPError, json.JSONDecodeError):
            answer = None
        parse = answer.get("parse") if isinstance(answer, dict) else None
        text = parse.get("text") if isinstance(parse, dict) else None
        if not isinstance(parse, dict) or not isinstance(text, str):
            return Declined(
                f"the wiki's {self.version} did not give '{name}', so the "
                "page itself was read"
            )
        document = parsed(text)
        for selector in _FURNITURE:
            for node in document.select(selector):
                node.decompose()
        source = parse.get("wikitext")
        unresolved = _tex_from_source(
            document, source if isinstance(source, str) else ""
        )
        maths_as_tex(document)
        resolve_addresses(document, page.url)
        shown = parse.get("displaytitle")
        title = (
            " ".join(parsed(shown).get_text(" ").split())
            if isinstance(shown, str) and shown.strip()
            else str(parse.get("title", name))
        )
        doubts = (
            (
                f"{unresolved} formulas are MathML whose TeX the wiki did not "
                "give, written as their text",
            )
            if unresolved
            else ()
        )
        return PageRead(
            markdown=as_markdown(str(document)),
            content=text.encode("utf-8"),
            title=title,
            doubts=doubts,
        )


def _tex_from_source(document: BeautifulSoup, wikitext: str) -> int:
    """Put the TeX the author wrote in place of each formula the wiki
    rendered as MathML only, and say how many could not be.

    A wiki serving native MathML (Wikipedia since 2025) writes no TeX into
    the page at all - no `alttext`, no fallback image. The source is the
    wikitext's `<math>` and `<chem>` tags, in the order the formulas
    appear. Matched by order only when the counts agree: a template that
    renders a formula would shift every one after it, and a formula in the
    wrong place is worse than one written as text.
    """
    rendered = [
        formula
        for formula in document.find_all("math")
        if not formula.get("alttext")
        and "mwe-math-element" in formula.get_attribute_list("class")
    ]
    if not rendered:
        return 0
    written = [
        rf"\ce{{{chemistry.strip()}}}" if chemistry is not None else tex.strip()
        for tex, chemistry in (
            (found["tex"], found["chemistry"])
            for found in _SOURCE_FORMULA.finditer(wikitext)
        )
    ]
    if len(written) != len(rendered):
        return len(rendered)
    for formula, tex in zip(rendered, written, strict=True):
        classes = formula.get_attribute_list("class")
        display = (
            "mwe-math-element-block" in classes or formula.get("display") == "block"
        )
        formula.replace_with(NavigableString(f"$${tex}$$" if display else f"${tex}$"))
    return 0


def _api_of(page: FetchedPage) -> str | None:
    """The wiki's `api.php`, from the `EditURI` link every page carries."""
    link = page.document.find("link", attrs={"rel": "EditURI"})
    if not isinstance(link, Tag):
        return None
    address = link.get("href")
    if not isinstance(address, str) or "api.php" not in address:
        return None
    endpoint = address.split("?", 1)[0]
    if endpoint.startswith("//"):
        endpoint = f"{page.url.split(':', 1)[0]}:{endpoint}"
    return endpoint


def _page_name(text: str) -> str | None:
    found = _PAGE_NAME.search(text)
    if found is None:
        return None
    try:
        name = json.loads(found.group(1))
    except json.JSONDecodeError:
        return None
    return name if isinstance(name, str) and name else None


__all__ = ["MediaWiki"]
