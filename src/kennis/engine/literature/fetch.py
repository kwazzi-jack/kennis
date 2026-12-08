"""Fetching a paper's text from arXiv's LaTeXML renderings.

Two sources emit the same `ltx_*`-classed DOM, so one converter serves both.
arXiv's own native HTML5 rendering is tried first because it is authoritative
and is being backfilled; `ar5iv` is the fallback because its historical
coverage is broader. A paper with neither - typically pre-arXiv-era, or never
preprinted - is reported unavailable.

**Nothing here raises for a paper it cannot get.** The identifier and the
bibliography are already in hand by the time this is called, and those are the
parts that stop the same paper landing twice; a missing body is a smaller loss
than a refused add. `convert_arxiv_html` is the exception, because a caller
handing it a specific document is asking whether *that* document converts.

Only arXiv is reached. A publisher's own PDF is served against a session
established by rendering the article page, so a standalone process cannot
follow the download link even when the paper is readable in a browser - see
`design/concerns.md`, entry 34.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final
from urllib.parse import urljoin

import httpx

from kennis.engine.courtesy import Disallowed, get_politely
from kennis.engine.errors import SourceUnreadable

if TYPE_CHECKING:
    from bs4 import BeautifulSoup, Tag

_ARXIV_HTML: Final = "https://arxiv.org/html/{arxiv_id}"
_AR5IV_HTML: Final = "https://ar5iv.labs.arxiv.org/html/{arxiv_id}"
_SOURCES: Final = (("arxiv-html", _ARXIV_HTML), ("ar5iv", _AR5IV_HTML))

_USER_AGENT: Final = "kennis-literature-fetch"
_REQUEST_TIMEOUT_SECONDS: Final = 30

# The container every LaTeXML-generated page wraps its content in, identical
# on both sources because ar5iv runs the same renderer.
_ARTICLE_SELECTOR: Final = "article.ltx_document"

# Chrome carrying no prose: the banner and report-an-issue furniture either
# site puts around the article.
_CHROME_SELECTORS: Final = (
    ".ltx_page_header",
    ".ltx_page_footer",
    "nav",
    "script",
    "style",
)


@dataclass(frozen=True, slots=True)
class PaperText:
    """A paper's body, and where it came from.

    `source` is `arxiv-html`, `ar5iv`, or `unavailable`, in which case
    `markdown` and `page_url` are both None and `reason` says what the sources
    answered. **The reason is the point of the field**: degrading a failure to
    "no text" is right for a paper arXiv has not rendered and wrong for a
    request arXiv refused, and the caller cannot tell those apart from a None.
    """

    markdown: str | None
    source: str
    page_url: str | None
    reason: str | None = None
    # No source answered at all, every request failing before a response:
    # the machine is offline or arXiv is down, and nothing was learned about
    # whether the paper is rendered (#721).
    unreached: bool = False


def fetch_paper(arxiv_id: str, *, client: httpx.Client | None = None) -> PaperText:
    """The text of one paper, or the answer that there is none.

    `client` is supplied by the caller so a test hands over a transport that
    never touches the network; left out, one is built and closed here.
    """
    owned = client is None
    active = client or httpx.Client(headers={"User-Agent": _USER_AGENT})
    refusals: list[str] = []
    answered = False
    try:
        for source, template in _SOURCES:
            page_url = template.format(arxiv_id=arxiv_id)
            markdown, refusal, reached = _rendering_at(active, page_url)
            if markdown is not None:
                return PaperText(markdown=markdown, source=source, page_url=page_url)
            answered = answered or reached
            if refusal is not None:
                refusals.append(f"{source} {refusal}")
    finally:
        if owned:
            active.close()
    return PaperText(
        markdown=None,
        source="unavailable",
        page_url=None,
        reason="; ".join(refusals) if refusals else "neither source has rendered it",
        unreached=not answered,
    )


# The labels LaTeX's itemize draws by default, at its four levels. Each says
# no more than markdown's own bullet does.
_DEFAULT_BULLETS: Final = frozenset({"\u2022", "\u2013", "\u2217", "\u00b7"})


def _one_marker_per_item(listing: Tag) -> None:
    """Leave one marker on each item of one LaTeXML list.

    LaTeXML turns the browser's marker off and draws the label itself, as
    `span.ltx_tag_item` before the item's paragraph, so markdown would
    write a bullet beside a bullet, or `1. 1.`, with the text on the line
    below. Decided per list, so a list is never half numbered: when every
    label says what markdown's marker will say - a default bullet, or the
    number at that position - the labels go. Otherwise every label stays,
    at the start of its item's text, and a numbered list becomes a bullet
    list: `\\item[(ii)]` is what the paper's text refers to, and `1. (ii)`
    would be two labels.
    """
    items = [
        child
        for child in listing.find_all("li", recursive=False)
        if "ltx_item" in child.get_attribute_list("class")
    ]
    labelled = [
        (entry, tag)
        for entry in items
        if (tag := entry.find(class_="ltx_tag_item", recursive=False)) is not None
    ]
    if not labelled:
        return
    start = int(str(listing.get("start") or 1)) if listing.name == "ol" else 1
    redundant = all(
        tag.get_text().strip() in _DEFAULT_BULLETS
        if listing.name == "ul"
        else tag.get_text().strip() == f"{start + items.index(entry)}."
        for entry, tag in labelled
    )
    for entry, tag in labelled:
        label = tag.get_text().strip()
        tag.decompose()
        if redundant:
            continue
        # Into the item's first paragraph, so the label and its text share
        # the marker's line.
        paragraph = entry.find(class_="ltx_p") or entry
        paragraph.insert(0, f"{label} ")
    if not redundant:
        listing.name = "ul"


def _as_display_maths(table: Tag, soup: BeautifulSoup) -> None:
    """A LaTeXML equation table as display maths, one paragraph per block
    (#737).

    LaTeXML sets a numbered equation as a table - pads either side, the
    number in a cell of its own - and a group as one row per line with each
    line's halves in cells. Kept as a table, an equation was never centred
    and one holding `|` was split into cells before its maths was read.
    One line: its TeX and `\\tag{n}`. Lines sharing at most one number:
    one `aligned` block, cells joined by `&`, tagged with that number. Lines
    numbered each: a block per line, because KaTeX takes one tag per
    display, so the alignment between them is given up for the numbers the
    text refers to.
    """
    lines: list[tuple[list[str], str | None]] = []
    for line in table.select("tr.ltx_eqn_row"):
        cells: list[str] = []
        number: str | None = None
        for cell in line.find_all("td", recursive=False):
            classes = set(cell.get_attribute_list("class"))
            if "ltx_eqn_eqno" in classes:
                number = cell.get_text(" ", strip=True).strip("()") or None
            elif not {"ltx_eqn_center_padleft", "ltx_eqn_center_padright"} & classes:
                # Kept when empty: a line continued at its relation has an
                # empty left cell, and it is still a column.
                cells.append(
                    " ".join(
                        str(maths.get("alttext") or "").strip()
                        for maths in cell.find_all("math")
                    ).strip()
                )
        if any(cells):
            lines.append((cells, number))
    numbers = [number for _, number in lines if number]
    if len(lines) > 1 and len(numbers) <= 1:
        rows = " \\\\ ".join(" & ".join(cells) for cells, _ in lines)
        blocks = [
            (
                f"\\begin{{aligned}}{rows}\\end{{aligned}}",
                numbers[0] if numbers else None,
            )
        ]
    else:
        blocks = [
            (" ".join(cell for cell in cells if cell), number)
            for cells, number in lines
        ]
    if not blocks:
        table.decompose()
        return
    paragraphs = []
    for tex, number in blocks:
        tagged = f"{tex}\\tag{{{number}}}" if number else tex
        paragraph = soup.new_tag("p")
        paragraph.string = f"$${tagged}$$"
        paragraphs.append(paragraph)
    table.replace_with(*paragraphs)


def convert_arxiv_html(html: str, page_url: str) -> str:
    """LaTeXML article HTML to markdown, keeping equations as their LaTeX.

    Every LaTeXML `math` element carries the original LaTeX in its `alttext`
    attribute, so replacing the element with that text keeps the equation
    legible without parsing the MathML tree it wraps.

    Raises `SourceUnreadable` when there is no article in the document. That
    is the check that matters rather than the status code: a bot challenge is
    served as HTTP 200 with a perfectly well-formed HTML body.
    """
    from bs4 import BeautifulSoup
    from markdownify import markdownify

    soup = BeautifulSoup(html, "html.parser")
    article = soup.select_one(_ARTICLE_SELECTOR)
    if article is None:
        raise SourceUnreadable(
            f"'{page_url}' served no LaTeXML article, so it is not the paper"
        )

    for selector in _CHROME_SELECTORS:
        for node in article.select(selector):
            node.decompose()

    for listing in article.select("ul, ol"):
        _one_marker_per_item(listing)

    for table in article.select("table.ltx_eqn_table"):
        _as_display_maths(table, soup)

    for element in article.find_all("math"):
        latex = str(element.get("alttext") or "").strip()
        if not latex:
            element.replace_with("")
            continue
        display = element.get("display") == "block"
        element.replace_with(f"$${latex}$$" if display else f"${latex}$")

    # The markdown leaves the site it came from, so a relative reference in it
    # would point at nothing. Images are referenced, not downloaded.
    for anchor in article.select("a[href]"):
        anchor["href"] = urljoin(page_url, str(anchor["href"]))
    for image in article.select("img[src]"):
        image["src"] = urljoin(page_url, str(image["src"]))

    markdown = markdownify(
        str(article),
        heading_style="ATX",
        escape_underscores=False,
        escape_asterisks=False,
        escape_misc=False,
    )
    return re.sub(r"\n{3,}", "\n\n", markdown).strip() + "\n"


def _rendering_at(
    client: httpx.Client, page_url: str
) -> tuple[str | None, str | None, bool]:
    """One source's markdown, why there is none when there is none, and
    whether the source answered at all.

    A 404 is the expected "not rendered here" answer and reports nothing: a
    paper arXiv has simply not rendered is the ordinary case, and saying so
    for every such paper would be noise. Anything else is worth reporting,
    because a refusal - arXiv answers a burst of requests with 406, from an
    address-level throttle whose window is minutes rather than seconds - is
    not the same news as an absence, and the caller writes the same stub for
    both.
    """
    try:
        response = get_politely(
            client,
            page_url,
            user_agent=_USER_AGENT,
            follow_redirects=True,
            timeout=_REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        if status == 404:
            return None, None, True
        return None, f"answered HTTP {status}", True
    except Disallowed:
        return None, "is not allowed by that host's robots.txt", True
    except httpx.HTTPError as error:
        return None, f"could not be reached: {error}", False

    # What came back has to be HTML before it is parsed as HTML. Without this,
    # a source answering with XML - an Atom feed, an error document - is fed
    # to an HTML parser, which warns rather than failing, and under
    # `filterwarnings = ["error"]` that warning is raised from inside a
    # function whose contract is never to raise.
    content_type = response.headers.get("content-type", "text/html")
    if "html" not in content_type:
        return None, f"answered with {content_type.split(';')[0]}, not HTML", True

    try:
        return convert_arxiv_html(response.text, page_url), None, True
    except SourceUnreadable as error:
        return None, str(error), True
