"""Changes every reader makes to a page's HTML before it becomes markdown.

Shared so that a page read through Confluence's API, a wiki's, or as an
article ends up with the same addresses and the same maths: what differs
between readers is where the HTML comes from, not what is done to it.
"""

from __future__ import annotations

import re
from typing import Final
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString

# Tags that are page chrome rather than content.
CHROME_TAGS: Final = (
    "script", "style", "nav", "header", "footer", "aside", "noscript",
)  # fmt: skip

# Addresses that already say where they lead, or lead nowhere to resolve.
_UNRESOLVED_PREFIXES: Final = ("#", "data:", "mailto:", "javascript:", "tel:")

# An image whose whole content is in its address and tiny: the 1x1 GIF a
# page draws until its script swaps in the real figure. 200 characters of
# base64 is 150 bytes, far below any real figure.
_PLACEHOLDER_LIMIT: Final = 200

# MediaWiki wraps every formula in `{\displaystyle ...}` (or
# `\textstyle`), which says how to size it and is not the formula.
_STYLE_WRAPPER: Final = re.compile(r"^\{\\(?:displaystyle|textstyle)\s*(.*)\}$", re.S)


# What a heading's link to itself shows, and the classes themes give it:
# a pilcrow, a section sign, a hash, a link symbol, or nothing.
_PERMALINK_MARKS: Final = frozenset({"\u00b6", "\u00a7", "#", "\U0001f517", ""})
_PERMALINK_CLASSES: Final = frozenset({"headerlink", "anchor-link", "anchorjs-link"})


def parsed(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def resolve_addresses(document: BeautifulSoup, base_url: str) -> None:
    """Make every link and image address absolute, against the page's own
    address or the `<base href>` it declares.

    A note's text is shown by the kennis window, so a root-relative link
    such as `/wiki/spaces/...` was resolved against the window's own
    address, 127.0.0.1, and led nowhere (Brian, 2026-12-15).
    """
    declared = document.find("base", href=True)
    if isinstance(declared, Tag):
        base_url = urljoin(base_url, str(declared["href"]))
    for tag_name, attribute in (("a", "href"), ("img", "src")):
        for node in document.find_all(tag_name):
            value = node.get(attribute)
            if not isinstance(value, str) or not value.strip():
                continue
            if value.startswith(_UNRESOLVED_PREFIXES):
                continue
            node[attribute] = urljoin(base_url, value.strip())


def maths_as_tex(document: BeautifulSoup) -> None:
    """Replace each formula with its TeX between dollar signs.

    MathML carries its source as `alttext`, and MediaWiki's fallback image
    carries the same as `alt`; either is the TeX the author wrote, which
    reads better and embeds better than MathML's markup or an image of it.
    A MediaWiki formula is a `.mwe-math-element` holding both, replaced
    whole so the TeX is not written twice.
    """
    for element in document.select(".mwe-math-element"):
        source = element.find("math", alttext=True)
        tex = str(source["alttext"]) if isinstance(source, Tag) else ""
        if not tex:
            image = element.find("img", alt=True)
            tex = str(image["alt"]) if isinstance(image, Tag) else ""
        if tex:
            display = element.select_one(".mwe-math-fallback-image-display") is not None
            element.replace_with(NavigableString(_delimited(tex, display=display)))
    for formula in document.find_all("math", alttext=True):
        display = formula.get("display") == "block"
        formula.replace_with(
            NavigableString(_delimited(str(formula["alttext"]), display=display))
        )


def _delimited(tex: str, *, display: bool) -> str:
    unwrapped = tex.strip()
    matched = _STYLE_WRAPPER.match(unwrapped)
    if matched:
        unwrapped = matched.group(1).strip()
    return f"$${unwrapped}$$" if display else f"${unwrapped}$"


def captions_as_paragraphs(document: BeautifulSoup) -> None:
    """Turn `<figcaption>` into `<p>`: an article extractor drops a
    caption it does not recognise as prose, and a figure's caption is
    often the only description of it a note will have."""
    for caption in document.find_all("figcaption"):
        caption.name = "p"


def remove_placeholder_images(document: BeautifulSoup) -> int:
    """Remove the images a script was meant to replace, and say how many.

    Each is a tiny image inlined in its own address - Confluence's figures
    are `data:image/gif;base64,R0lGODlhAQAB...`, a 1x1 transparent GIF -
    which means the figure was never in the page, and every one is a figure
    the note does not have (#87).
    """
    removed = 0
    for image in document.find_all("img"):
        source = image.get("src")
        if (
            isinstance(source, str)
            and source.startswith("data:image/")
            and len(source) < _PLACEHOLDER_LIMIT
        ):
            image.decompose()
            removed += 1
    return removed


def remove_permalinks(document: BeautifulSoup) -> None:
    """Remove the link to itself a heading carries.

    Sphinx, Jupyter and many blog themes put a pilcrow or a hash after
    each heading, linking to its anchor; as markdown it becomes
    `Results[\u00b6](...#Results)`, part of the heading's name.
    """
    for heading in document.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
        for link in heading.find_all("a"):
            classes = link.get_attribute_list("class")
            mark = link.get_text(strip=True) in _PERMALINK_MARKS
            if mark or any(name in _PERMALINK_CLASSES for name in classes):
                link.decompose()


def remove_chrome(document: BeautifulSoup) -> None:
    for tag_name in CHROME_TAGS:
        for node in document.find_all(tag_name):
            node.decompose()


def as_markdown(html: str) -> str:
    """HTML to markdown, as every reader writes it.

    Emphasis inside a heading is unwrapped: Confluence bolds headings an
    author styled by hand, and `# **Leakage calibration**` is a heading
    whose name search and a contents list then spell differently.
    """
    from markdownify import markdownify

    document = parsed(html)
    remove_permalinks(document)
    for heading in document.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
        for emphasis in heading.find_all(["strong", "b", "em", "i"]):
            emphasis.unwrap()
    markdown = markdownify(
        str(document),
        heading_style="ATX",
        escape_underscores=False,
        escape_asterisks=False,
        escape_misc=False,
    )
    return re.sub(r"\n{3,}", "\n\n", markdown).strip() + "\n"


def whole_page_markdown(document: BeautifulSoup, base_url: str | None) -> str:
    """The whole page as markdown, less the tags that are always chrome.

    The fallback when nothing better is known about a page: not structure-
    aware, so a site's banners in ordinary `<div>`s come through, which is
    what the article reader and the guard are for.
    """
    remove_chrome(document)
    remove_placeholder_images(document)
    maths_as_tex(document)
    if base_url is not None:
        resolve_addresses(document, base_url)
    body = document.body or document
    return as_markdown(str(body))


def visible_text(document: BeautifulSoup) -> str:
    """The words a reader of the page would see, chrome tags aside."""
    copy = parsed(str(document.body or document))
    remove_chrome(copy)
    return " ".join(copy.get_text(" ").split())


__all__ = [
    "CHROME_TAGS",
    "as_markdown",
    "captions_as_paragraphs",
    "maths_as_tex",
    "parsed",
    "remove_chrome",
    "remove_placeholder_images",
    "resolve_addresses",
    "visible_text",
    "whole_page_markdown",
]
