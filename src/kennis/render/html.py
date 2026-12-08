"""A corpus document as HTML.

The third rendering of the same text. `render/markdown.py` splits a
body into the blocks a terminal styles differently; this converts it
for a browser. Both are in `render/` because neither is an interface
library - markdown-it is a converter - and the layering allows the
renderer to be shared by any front end that wants it.

Three rules here come from measuring the corpus rather than from
taste, and each would be easy to remove as an over-complication.

**Maths is protected before markdown sees it.** `$x*y*z$` renders as
`$x<em>y</em>z$` through plain markdown-it, because `*y*` is emphasis
before it is TeX. One paper in the corpus carries 343 inline maths
spans, so without `dollarmath` most of that document is corrupted.

**Display maths is also written on one line.** A converted paper puts
equations in table cells, where only inline rules run, so it writes
`$$...$$` inline rather than as a block. Without `double_inline` the
inline rule matches the inner pair and the outer dollars survive as
text: 104 of them in one paper, 13 of 55 documents affected. With it
on, `mdit_py_plugins` renders that token as a `<div>`, which inside a
`<p>` is nesting a browser escapes by closing the paragraph early. So
kennis renders all four maths tokens itself, and the inline forms are
spans.

**A local figure is drawn only where the caller says its file is
held.** A conversion keeps the images its markdown links (#134), but a
document converted before that refers to `images/<sha>.jpg` and has no
such file. An `<img>` pointing at nothing renders as a broken icon,
which says "this interface is faulty" rather than "this document lost
its figures". So the caller supplies `FigureAddress`, and a reference
it has no address for is a placeholder saying the true thing.

**A remote figure is an outbound request the user did not make.**
Rendering an arXiv paper would tell arxiv.org which paper is being
read and when. rules.md 4.5 says sending a document to a third party
is never a default; fetching on their behalf is the same shape, so
remote images are blocked, the host is named, and loading them is a
choice.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Final
from urllib.parse import unquote, urlparse

from markdown_it import MarkdownIt
from markdown_it.renderer import RendererProtocol
from markdown_it.rules_core import StateCore
from markdown_it.token import Token
from markdown_it.utils import EnvType, OptionsDict
from mdit_py_plugins.dollarmath import dollarmath_plugin
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

from kennis.render.words import DOCS_SITE

# What stands in for an image that is not shown. Two different facts,
# so two different sentences: one is a file the conversion lost and
# the other is a fetch that was declined on the reader's behalf.
IMAGE_MISSING: Final = "figure not kept by the conversion"
IMAGE_BLOCKED: Final = "figure not loaded from"
# A figure asked for that never arrived (#735): shown in its frame by
# `static/figures.js` on the image's `error`.
IMAGE_UNLOADED: Final = "figure could not be loaded from"
IMAGE_UNSHOWN: Final = "figure could not be shown"
# A figure arXiv's own HTML rendering has no image for (#738): LaTeXML
# writes one it could not convert as `<img src="">`, and the converter
# resolved that to the paper's page. The fault is arXiv's, and the words
# say so, so it is not read as kennis losing a figure.
IMAGE_NOT_IN_ARXIV_HTML: Final = (
    "figure missing from arXiv's HTML version of this paper: arXiv could "
    "not render it, so there is no image to load"
)
# What the reader sees beside the box's icon, and the link that says why.
# The anchor is declared in the docs page as `{#arxiv-missing-figures}`,
# and a test reads it from there.
IMAGE_NOT_IN_ARXIV_SHORT: Final = "Missing from arXiv's HTML"
KNOWN_ISSUE_LABEL: Final = "Known issue"
ARXIV_MISSING_FIGURES_ISSUE: Final = (
    f"{DOCS_SITE}reference/known-issues/#arxiv-missing-figures"
)
# The page itself, `/html/<id>` with an optional version and slash and
# nothing below it; a real figure is always a file below the id. Old-style
# identifiers carry their archive and a slash (`hep-th/9901001`).
_ARXIV_PAGE: Final = re.compile(
    r"/html/(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?/?"
)
_ARXIV_HOSTS: Final = frozenset({"arxiv.org", "www.arxiv.org"})

_REMOTE_SCHEMES: Final = frozenset({"http", "https"})

# markdown-it hands a render rule five positional arguments and wants a
# string back. Written out rather than left as `Any`, because the whole
# point of a rule here is that it is *ours* - the two image decisions
# live inside one - and an untyped callback is where a wrong argument
# order survives review.
# Where the window serves a figure the corpus holds, given the name of its
# file as the document's markdown refers to it, or None when no such file is
# held. Supplied by the caller: `render/` reads no disk and knows no route.
type FigureAddress = Callable[[str], str | None]

type RenderRule = Callable[
    [RendererProtocol, Sequence[Token], int, OptionsDict, EnvType], str
]


@dataclass(frozen=True, slots=True)
class MarkedRange:
    """A range of the source to mark, and the anchor to give it.

    `start` and `end` are character offsets into the same string the
    renderer is handed, which is what `Chunk.char_start` and
    `char_end` already are. The anchor is the fragment a link points
    at, composed by the caller rather than here: `render/` is told
    which passage to mark and does not decide what a chunk is called.
    """

    start: int
    end: int
    anchor: str


@dataclass(frozen=True, slots=True)
class Band:
    """A range of the source carrying some names: a tagged passage (#50).

    `end` is exclusive, as a chunk's is."""

    start: int
    end: int
    names: frozenset[str]


@dataclass(frozen=True, slots=True)
class RunHtml:
    """The HTML set around one run of blocks carrying the same names. The
    caller composes it - a run's tags, its marker - and `render/` only
    places it, as it places a mark it was told of."""

    opening: str
    closing: str


type RunOf = Callable[[frozenset[str]], RunHtml]


def to_html(
    markdown: str,
    *,
    load_remote_images: bool = False,
    marked: MarkedRange | None = None,
    without_title: str | None = None,
    terms: Sequence[str] = (),
    heading_anchors: bool = False,
    bands: Sequence[Band] = (),
    run: RunOf | None = None,
    figure_address: FigureAddress | None = None,
    trusted_hosts: frozenset[str] = frozenset(),
    source_offsets: bool = False,
) -> str:
    """`markdown` as HTML, safe to place in a page.

    `source_offsets` gives every top-level block `data-source="start
    end"`: the character offsets of its lines in `markdown`, end
    exclusive. A selection made on the page is looked for in the
    markdown between them (#50); an attribute moves nothing on the page.

    `trusted_hosts` are hosts the reader named once (#660): a figure held
    at one over HTTPS is loaded as `load_remote_images` loads every one.
    A passage takes none, because a search result is not a document the
    reader opened.

    `figure_address` says where a local figure is served; without it, or
    where it answers None, the figure is a placeholder.

    `load_remote_images` is off by default and is a per-request
    decision rather than a setting, because the reader consenting to
    tell a publisher about one paper has not consented about the next.

    `marked` wraps the blocks a character range covers, so a reader
    arriving from a search hit lands on the passage rather than at the
    top of a nineteen-page paper. Omitted, the output is byte for byte
    what it was before marking existed.

    `without_title` drops a leading heading that only repeats the
    document's own title. 44 of the 45 crawled pages in one corpus
    open with an `# H1` saying what the frontmatter already says, so
    a reader saw the title twice with the provenance between the two
    copies.

    **Dropped from the tokens, never from the text.**
    `Chunk.char_start` and `char_end` address `Document.body`, so
    editing that string before rendering would put every chunk mark
    out by the heading's length. Concern #353.

    `terms` are the reader's own words, marked on the text the corpus
    holds and never inside code or maths, by the rule a snippet uses.

    `heading_anchors` gives each heading the id `headings_of` names, for
    a page that offers an outline. Off by default, because a results
    page draws several passages and the same id twice is not HTML.

    `bands` are tagged passages, drawn by `run` around each run of
    top-level blocks that carry the same names (#50). Placed last, after
    the mark and after the repeated title is dropped, so a run never keeps
    the title in place and never crosses the mark.
    """
    parser = _parser(
        load_remote_images=load_remote_images,
        figure_address=figure_address,
        trusted_hosts=trusted_hosts,
    )
    pattern = query_pattern(terms)
    if (
        marked is None
        and without_title is None
        and pattern is None
        and not heading_anchors
        and not (bands and run is not None)
        and not source_offsets
    ):
        return str(parser.render(markdown))
    tokens = parser.parse(markdown)
    if source_offsets:
        _mark_sources(tokens, markdown)
    if marked is not None:
        tokens = _wrapped(tokens, markdown, marked)
    if without_title is not None:
        tokens = _without_title(tokens, without_title)
    if bands and run is not None:
        tokens = _with_runs(tokens, markdown, bands, run)
    if pattern is not None:
        _mark_text(tokens, pattern)
    if heading_anchors:
        for token in tokens:
            if token.type in _HEADINGS and token.map is not None:
                token.attrSet("id", _heading_anchor(token.map[0]))
    return str(parser.renderer.render(tokens, parser.options, {}))


@dataclass(frozen=True, slots=True)
class Heading:
    """One heading of a document, for an outline."""

    level: int
    text: str
    anchor: str


def _heading_anchor(line: int) -> str:
    """A heading's id, from the source line it starts on.

    The line rather than a count of headings, so the anchor is the same
    whether or not the leading title heading was dropped from the tokens.
    """
    return f"heading-{line}"


def headings_of(markdown: str, *, without_title: str | None = None) -> list[Heading]:
    """The headings `to_html` draws, in order, with the ids it gives them.

    The text is the heading's source, which is what a reader recognises;
    inline markup in a heading is rare and is shown as written.
    """
    tokens = _parser(load_remote_images=False).parse(markdown)
    if without_title is not None:
        tokens = _without_title(tokens, without_title)
    return [
        Heading(
            level=int(opening.tag.removeprefix("h")),
            text=inline.content.strip(),
            anchor=_heading_anchor(opening.map[0]),
        )
        for opening, inline in pairwise(tokens)
        if opening.type in _HEADINGS and opening.map is not None
    ]


@dataclass(frozen=True, slots=True)
class PassageHtml:
    """A chunk rendered once, parted where the reader's words first occur.

    `lead` is the blocks before the first block holding a mark, and
    `body` the rest; together they are exactly `to_html(markdown,
    terms=...)`. `fits` says whether both could be shown whole with
    nothing to open: short enough, and holding nothing - a table, a code
    block, a display equation - whose height its characters do not say.
    It counts the lead too, since a passage that fits shows its lead; a
    note's title heading alone is no reason to offer an opening.

    `heading` is the section the passage is from, escaped and marked, for
    the card's header; empty when there is no section to name.
    """

    lead: str
    body: str
    fits: bool
    heading: str = ""


# Blocks whose height is not their length in characters.
_TALL: Final = frozenset(
    {"table_open", "fence", "code_block", "math_block", "math_block_label"}
)


def passage_html(
    markdown: str,
    *,
    terms: Sequence[str],
    fits: int,
    section: str | None = None,
    title: str | None = None,
    figure_address: FigureAddress | None = None,
    opens_at: int | None = None,
) -> PassageHtml:
    """`markdown` rendered as `to_html` would, in two parts (#454).

    `opens_at` is a character offset into `markdown` - where the words a
    tag filter admitted the passage by begin (#50, unit 3b) - and the body
    starts at the top-level block holding it, before or after the reader's
    marked words: those words are why the passage was admitted, and the
    command line's snippet is cut from them too. The block is found by its
    source lines, because the words themselves are drawn by the browser,
    not marked here.

    The part is decided after marking, by where a mark was drawn, so a
    term that occurs only in a link's address - which the reader never
    sees - does not move it. With no mark at all everything is `body`:
    a hit found by meaning alone is shown from its start.

    The card's head says the `section` and the document's `title`, so a
    heading opening the passage with either's words is dropped from the
    tokens rather than said twice (#426) - the title regardless of case,
    as `hit_title_parts` compares them. Only the first block and only the
    same words: any other heading is text the reader has not been shown
    elsewhere.

    A figure drawn by `figure_address` is tall as a table is, so a passage
    holding one does not fit.
    """
    parser = _parser(load_remote_images=False, figure_address=figure_address)
    tokens = parser.parse(markdown)
    if len(tokens) >= 3 and tokens[0].type == "heading_open":
        words = tokens[1].content.strip()
        if (section and words == section.strip()) or (
            title and words.casefold() == title.strip().casefold()
        ):
            tokens = tokens[3:]
    pattern = query_pattern(terms)
    if pattern is not None:
        _mark_text(tokens, pattern)
    starts = [
        at for at, token in enumerate(tokens) if token.level == 0 and token.nesting >= 0
    ]
    marked_at = next(
        (
            start
            for start, end in pairwise([*starts, len(tokens)])
            if any(_holds_a_mark(token) for token in tokens[start:end])
        ),
        None,
    )
    annotated_at = (
        None
        if opens_at is None
        else _block_holding(tokens, starts, markdown.count("\n", 0, opens_at))
    )
    first = (
        annotated_at
        if annotated_at is not None
        else marked_at
        if marked_at is not None
        else 0
    )
    length = sum(len(token.content) for token in tokens if token.type == "inline")
    return PassageHtml(
        lead=str(parser.renderer.render(tokens[:first], parser.options, {})),
        body=str(parser.renderer.render(tokens[first:], parser.options, {})),
        fits=length <= fits
        and not any(token.type in _TALL for token in tokens)
        and not _draws_a_figure(tokens, figure_address),
        heading=(
            ""
            if not section
            else _escaped(section)
            if pattern is None
            else marked_text(section, pattern)
        ),
    )


def _holds_a_mark(token: Token) -> bool:
    """Whether `_mark_text` drew a mark in this token."""
    return any(
        child.type == "html_inline" and "<mark>" in child.content
        for child in token.children or ()
    )


# An emphasis mark left unmatched at a word's edge, as a selection that
# begins or ends inside `*gains*` holds; one inside a word (`snake_case`) is
# the word's own.
_LOOSE_EMPHASIS: Final = re.compile(r"(?<=\w)[*_]+(?!\w)|(?<!\w)[*_]+(?=\w)")


def drawn_text(markdown: str) -> str:
    """The text a page draws for a stretch of inline markdown, as a line:
    a link's words without its address, an image's description, code as it
    stands, maths as its TeX between dollars, emphasis marks gone, and
    whitespace collapsed. For quoting a selection the reader made (#50)."""
    parser = _parser(
        load_remote_images=False, figure_address=None, trusted_hosts=frozenset()
    )
    pieces: list[str] = []
    for token in parser.parseInline(markdown):
        for child in token.children or ():
            if child.type == "text":
                pieces.append(_LOOSE_EMPHASIS.sub("", child.content))
            elif child.type in ("code_inline", "image"):
                pieces.append(child.content)
            elif child.type == "math_inline":
                pieces.append(f"${child.content}$")
            elif child.type in ("softbreak", "hardbreak"):
                pieces.append(" ")
    return " ".join("".join(pieces).split())


def terms_of(question: str) -> tuple[str, ...]:
    """The reader's words, as the marker looks for them.

    Split on whitespace and nothing cleverer. The index tokenises its
    own way and this does not pretend to match it - what is marked is
    what was typed.
    """
    return tuple(question.split())


# Below this a term matches most of the page. Two characters is not
# a judgement about which words are worth marking - it is the point
# at which the mark stops carrying information.
_SHORTEST_TERM: Final = 2


def _block_holding(
    tokens: Sequence[Token], starts: Sequence[int], line: int
) -> int | None:
    """The position of the top-level block whose source lines hold `line`,
    or None when no block does (a blank line between two)."""
    for start in starts:
        lines = tokens[start].map
        if lines is not None and lines[0] <= line < lines[1]:
            return start
    return None


def query_pattern(terms: Sequence[str]) -> re.Pattern[str] | None:
    """One expression matching any term, whole and regardless of case.

    `re.escape`, because these are a person's words and a query of
    `.*` must match those two characters rather than everything. Nothing
    is stemmed: the index stems and this does not, so "calibration" will
    not mark "calibrate", and prefix-matching to fix that would mark
    "calibrate" inside "recalibrated", a match the search did not make.
    """
    wanted = sorted(
        {term for term in terms if len(term) >= _SHORTEST_TERM},
        key=len,
        reverse=True,
    )
    if not wanted:
        return None
    joined = "|".join(re.escape(term) for term in wanted)
    # `\b` alone fails on a term ending in a non-word character, so
    # the boundary is asserted by lookaround on word characters.
    return re.compile(rf"(?<!\w)(?:{joined})(?!\w)", re.IGNORECASE)


def marked_text(text: str, pattern: re.Pattern[str]) -> str:
    """Escape the text and wrap each match, keeping the corpus's spelling.

    The replacement uses what was matched rather than what was searched
    for, so "ASTRONOMY" in the document stays "ASTRONOMY" when the query
    said "astronomy". The text kennis quotes is not kennis's to re-spell.
    """
    out: list[str] = []
    last = 0
    for found in pattern.finditer(text):
        out.append(_escaped(text[last : found.start()]))
        out.append(f"<mark>{_escaped(found.group(0))}</mark>")
        last = found.end()
    out.append(_escaped(text[last:]))
    return "".join(out)


def _mark_text(tokens: Sequence[Token], pattern: re.Pattern[str]) -> None:
    """Mark the reader's words on text and inline code, in place.

    **On tokens, never on finished HTML**, where a query of "class"
    would rewrite `class="..."`. A marked token becomes `html_inline`,
    whose content the renderer writes as it is: `html=False` stops the
    parser making such tokens from the corpus's text, not the renderer
    writing one kennis made, and `marked_text` escaped every character.

    Inline code is marked, as the snippet marks it: a search for
    `solve_gains` is a search for the code. Maths is another token
    type and never reached, because a `<mark>` inside TeX is markup
    KaTeX renders or refuses. A fenced block is left alone, because
    its HTML is the highlighter's.
    """
    for token in tokens:
        for child in token.children or ():
            if not pattern.search(child.content):
                continue
            if child.type == "text":
                child.type = "html_inline"
                child.content = marked_text(child.content, pattern)
            elif child.type == "code_inline":
                child.type = "html_inline"
                child.content = f"<code>{marked_text(child.content, pattern)}</code>"


def _words_of(text: str) -> str:
    """`text` as a comparison sees it: case folded, space collapsed."""
    return " ".join(text.split()).casefold()


def _without_title(tokens: list[Token], title: str) -> list[Token]:
    """`tokens` without a leading `# ` heading that repeats `title`.

    Only the first block, and only the same words - regardless of case
    and of runs of space, as a passage's head compares them (#426): the
    reviews of 2026-10-13 found "gain solutions" over "Gain solutions".
    A document whose first heading says something else is
    a document with a heading, and removing it would lose text the
    corpus holds. A `##` is left alone too - a second-level heading
    is structure, not a title.

    Any wrapper `_wrapped` opened is stepped over rather than
    removed, so a mark that began at the title still opens in the
    right place.
    """
    at = 0
    while at < len(tokens) and tokens[at].type not in _HEADINGS:
        if tokens[at].type != "html_block" and not tokens[at].type.endswith("_open"):
            return tokens
        at += 1
    if at + 2 >= len(tokens) or tokens[at].tag != "h1":
        return tokens
    inline = tokens[at + 1]
    if inline.type != "inline" or _words_of(inline.content) != _words_of(title):
        return tokens
    return tokens[:at] + tokens[at + 3 :]


_HEADINGS: Final = frozenset({"heading_open"})


def _wrapped(tokens: list[Token], markdown: str, marked: MarkedRange) -> list[Token]:
    """`tokens` with an element opened before, and closed after, the
    blocks that `marked` covers.

    **Block-granular, and that is the decision.** Measured on the
    corpus held: 510 of 524 chunks begin and end exactly on a
    top-level block boundary. The 14 that do not are prose paragraphs
    longer than `ChunkParameters.size`, which the packer is allowed to
    bisect; for those this marks the containing paragraph, which shows
    more than the chunk and never less. Marking the exact characters
    would mean mapping offsets through markdown-it's inline tokens,
    which do not carry reliable source positions.

    One element around the whole run rather than one per block,
    because a chunk is one passage: marking each paragraph separately
    would read as three matches where the index recorded one.
    """
    offsets = _line_offsets(markdown)
    # `-1` because an offset that falls inside a line belongs to that
    # line, and `bisect_right` returns the line after it.
    first_line = max(0, bisect_right(offsets, marked.start) - 1)
    # `end` is exclusive and, for a block-aligned range, is the offset
    # of the line after the block - which is the exclusive end of the
    # line range too.
    last_line = bisect_left(offsets, marked.end)

    covered = [
        position
        for position, token in enumerate(tokens)
        if token.level == 0
        and token.nesting != -1
        and token.map is not None
        and token.map[0] < last_line
        and token.map[1] > first_line
    ]
    if not covered:
        # A range that reaches no block. The staleness guard is what
        # should prevent this; rendering the document unmarked is what
        # happens if it ever does not, and it is the harmless outcome.
        return tokens

    opening = Token("html_block", "", 0)
    opening.content = f'<div class="chunk" id="{_escaped(marked.anchor)}">\n'
    closing = Token("html_block", "", 0)
    closing.content = "</div>\n"

    # After the *closing* token of the last covered block, not after
    # the opening one: a container's opening token is what `covered`
    # holds, and its children and closer follow it.
    end = _closes_at(tokens, covered[-1])
    return [
        *tokens[: covered[0]],
        opening,
        *tokens[covered[0] : end],
        closing,
        *tokens[end:],
    ]


def _with_runs(
    tokens: list[Token], markdown: str, bands: Sequence[Band], run: RunOf
) -> list[Token]:
    """`tokens` with `run`'s HTML around each run of top-level blocks that
    carry the same names.

    **Decided per block, not per band.** A block carries the union of the
    names of every band reaching it, by `_wrapped`'s line rule, and
    consecutive blocks with the same non-empty set are one run. Two
    adjacent passages with the same tags are therefore one run with nothing
    to merge (Brian, #50), and a block two passages share carries both.

    **A run never spans an element placed here before it** - the search
    mark's `<div>`, which has no source position - so the two nest, and a
    browser does not close one early and redraw the page its own way.
    """
    offsets = _line_offsets(markdown)
    # `-1` because an offset inside a line belongs to that line; `end` is
    # exclusive, so `bisect_left` gives the line after the band.
    reaches = [
        (
            max(0, bisect_right(offsets, band.start) - 1),
            bisect_left(offsets, band.end),
            band.names,
        )
        for band in bands
    ]
    # (first position, one past the last, names) for each run.
    runs: list[tuple[int, int, frozenset[str]]] = []
    position = 0
    while position < len(tokens):
        token = tokens[position]
        if token.level != 0 or token.nesting == -1 or token.map is None:
            position += 1
            continue
        first, last = token.map
        names = frozenset(
            name
            for start, end, carried in reaches
            if start < last and end > first
            for name in carried
        )
        end = _closes_at(tokens, position)
        if names and runs and runs[-1][1] == position and runs[-1][2] == names:
            runs[-1] = (runs[-1][0], end, names)
        elif names:
            runs.append((position, end, names))
        position = end
    if not runs:
        return tokens
    placed: list[Token] = []
    previous = 0
    for start, end, names in runs:
        html = run(names)
        opening = Token("html_block", "", 0)
        opening.content = f"{html.opening}\n"
        closing = Token("html_block", "", 0)
        closing.content = f"{html.closing}\n"
        placed.extend([*tokens[previous:start], opening, *tokens[start:end], closing])
        previous = end
    placed.extend(tokens[previous:])
    return placed


def _mark_sources(tokens: list[Token], markdown: str) -> None:
    """Each top-level block's `data-source`: where its lines are in
    `markdown`, by the line rule `_wrapped` reads them back with."""
    offsets = _line_offsets(markdown)
    for token in tokens:
        if token.level != 0 or token.nesting == -1 or token.map is None:
            continue
        first, last = token.map
        token.attrSet(
            "data-source",
            f"{offsets[first]} {offsets[min(last, len(offsets) - 1)]}",
        )


def _source_attribute(token: Token) -> str:
    """` data-source="..."` for a block kennis draws by its own rule, which
    markdown-it's attribute rendering never reaches."""
    source = token.attrGet("data-source")
    return "" if source is None else f' data-source="{_escaped(str(source))}"'


def _closes_at(tokens: list[Token], position: int) -> int:
    """One past the token that closes the block opening at `position`.

    A paragraph is `paragraph_open`, `inline`, `paragraph_close`; a
    table is deeper. Walking the nesting counter rather than assuming
    a depth is what makes this work for both.
    """
    if tokens[position].nesting != 1:
        return position + 1
    depth = 0
    for index in range(position, len(tokens)):
        depth += tokens[index].nesting
        if depth == 0:
            return index + 1
    return len(tokens)


def _line_offsets(text: str) -> list[int]:
    """The character offset each line starts at.

    The same walk `rag/chunking.py::_blocks` does in the other
    direction: it turns markdown-it's line numbers into offsets to
    record a chunk, and this turns them back to find it again.
    """
    offsets = [0]
    for line in text.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    return offsets


def _draws_a_figure(
    tokens: Sequence[Token], figure_address: FigureAddress | None
) -> bool:
    """Whether any of `tokens` holds a local figure that will be drawn."""
    if figure_address is None:
        return False
    return any(
        _held_address(child, figure_address) is not None
        for token in tokens
        for child in token.children or ()
        if child.type == "image"
    )


def _held_address(image: Token, figure_address: FigureAddress | None) -> str | None:
    """Where a local image token's file is served, or None: a remote
    reference, no caller to ask, or no such file."""
    # `attrGet` is typed as returning a number too, because an attribute
    # can be one. A `src` cannot, and coercing is honest where asserting
    # the type would be a claim about someone else's parser.
    source = str(image.attrGet("src") or "")
    if figure_address is None or urlparse(source).scheme in _REMOTE_SCHEMES:
        return None
    # The parser percent-encodes a reference; a file is named decoded.
    return figure_address(unquote(source))


def _parser(
    *,
    load_remote_images: bool,
    figure_address: FigureAddress | None = None,
    trusted_hosts: frozenset[str] = frozenset(),
) -> MarkdownIt:
    """A parser configured for corpus text.

    `html=False` is the important argument and not a default worth
    relying on implicitly: a corpus document is text from outside -
    a converter's output, a crawled page - and rendering its raw HTML
    would let a crawled page place a script on a page that is
    authorised to reach this corpus.
    """
    parser = MarkdownIt("commonmark", {"html": False, "linkify": False})
    parser.enable("table")
    parser.use(dollarmath_plugin, double_inline=True)
    parser.add_render_rule("fence", _render_fence)
    for token_type, element, classes in _MATHS_ELEMENTS:
        parser.add_render_rule(token_type, _maths_rule(element, classes))
    parser.add_render_rule(
        "image",
        _image_rule(
            load_remote_images=load_remote_images,
            figure_address=figure_address,
            trusted_hosts=trusted_hosts,
        ),
    )
    parser.add_render_rule("link_open", _render_link_open)
    parser.core.ruler.push("figure_captions", _mark_figure_captions)
    return parser


# A caption's first word, as converters write it: "Figure 2:", "Fig. 1.",
# "FIGURE 3." - a space after it, so "Figures are kept" is not one.
_CAPTION_START: Final = re.compile(r"(?:Figure|FIGURE|Fig\.)\s")
# What may stand beside an image in a paragraph that holds only images.
_BESIDE_AN_IMAGE: Final = frozenset({"image", "softbreak", "hardbreak"})


def _mark_figure_captions(state: StateCore) -> None:
    """Mark the text that captions a figure, so the stylesheet can set it
    under its figure (Brian, 2026-12-03, #738).

    Two layouts, both in the corpus: the paragraph after one that holds
    only images, whose class becomes `figure-caption`; or the text after a
    line break in the image's own paragraph, wrapped in
    `span.figure-caption`. Markup is added and no word is changed, and no
    block is added or merged, so chunk marks and the annotation's blocks
    address the same blocks as before.
    """
    tokens = state.tokens
    for position, token in enumerate(tokens):
        if token.type != "inline" or not _holds_an_image(token):
            continue
        children = token.children or []
        if _images_only(children):
            following = position + 2
            if (
                following + 1 < len(tokens)
                and tokens[following].type == "paragraph_open"
                and _CAPTION_START.match(tokens[following + 1].content)
            ):
                tokens[following].attrJoin("class", "figure-caption")
            continue
        _wrap_a_caption_after_a_break(children)


def _holds_an_image(token: Token) -> bool:
    return any(child.type == "image" for child in token.children or ())


def _images_only(children: list[Token]) -> bool:
    return all(
        child.type in _BESIDE_AN_IMAGE
        or (child.type == "text" and not child.content.strip())
        for child in children
    )


def _wrap_a_caption_after_a_break(children: list[Token]) -> None:
    """In `![](x.jpg)  ` then `Fig. 1. ...`, wrap what follows the break,
    when only images come before it and it begins as a caption does."""
    for position, child in enumerate(children):
        if child.type not in ("softbreak", "hardbreak"):
            continue
        before = children[:position]
        after = children[position + 1 :]
        if not (any(c.type == "image" for c in before) and _images_only(before)):
            return
        if not after or after[0].type != "text":
            return
        if not _CAPTION_START.match(after[0].content):
            return
        opening = Token("html_inline", "", 0)
        opening.content = '<span class="figure-caption">'
        closing = Token("html_inline", "", 0)
        closing.content = "</span>"
        children[position + 1 : position + 1] = [opening]
        children.append(closing)
        return


# Which element each maths token becomes, and what it is called.
#
# **`display` is the one class both files read.** `static/typeset.js`
# chooses KaTeX's `displayMode` from it, so the rule lives here and the
# script asks rather than holding a second copy of it. `inline` and
# `block` are for CSS, which wants to know the element's flow and not
# how it is typeset.
#
# The inline forms are spans because that is the whole reason the
# double-inline case exists: it appears inside paragraphs and table
# cells, where a block element is nesting the browser undoes.
_MATHS_ELEMENTS: Final[tuple[tuple[str, str, str], ...]] = (
    ("math_inline", "span", "math inline"),
    ("math_inline_double", "span", "math inline display"),
    ("math_block", "div", "math block display"),
    ("math_block_label", "div", "math block display"),
)


# An optional argument with nothing in it, which KaTeX will not read.
#
# MinerU writes `\begin{array}[]{c}`. LaTeX's `array` takes `t`, `b`
# or `c` in that position and an empty one is not valid there either,
# so it is an artefact of the conversion rather than something an
# author wrote. KaTeX reads the `[`, looks for a column alignment and
# fails on the `]`; that put 16 of one paper's 419 expressions on the
# page as red source text.
#
# Measured across the corpus held: 30 occurrences, every one of them
# `\begin{array}[]` and every one empty. No other environment carries
# an option at all.
#
# **Only when it is empty, and only at render time.** A real option
# changes how the environment is set, so dropping one would change
# the maths rather than repair the conversion. And the document on
# disk is untouched: `Chunk.char_start` and `char_end` address
# `Document.body`, so editing that string would move every mark.
_EMPTY_OPTION: Final = re.compile(r"(\\begin\{[A-Za-z*]+\})\[\s*\]")


def _without_empty_options(maths: str) -> str:
    """`maths` with an empty `\\begin{...}[]` option removed."""
    return _EMPTY_OPTION.sub(r"\1", maths)


def _maths_rule(element: str, classes: str) -> RenderRule:
    """The render rule for one maths token type.

    The content is escaped here rather than by the plugin, because
    these rules replace the plugin's own. TeX is full of characters
    that are markup in HTML - `<`, `>`, `&` all appear in ordinary
    expressions - and KaTeX reads `textContent`, which is the
    unescaped text again.
    """

    def render_maths(
        renderer: RendererProtocol,
        tokens: Sequence[Token],
        index: int,
        options: OptionsDict,
        env: EnvType,
    ) -> str:
        token = tokens[index]
        maths = _without_empty_options(token.content)
        source = _source_attribute(token) if element == "div" else ""
        drawn = f'<{element} class="{classes}"{source}>{_escaped(maths)}</{element}>'
        if token.info:
            # `$$ ... $$ (eq1)` - the label is what the document's own
            # cross-references point at, so dropping it loses the only
            # handle a reader has on the equation.
            drawn += f'<span class="math-label">({_escaped(token.info)})</span>'
        return drawn + "\n" if element == "div" else drawn

    return render_maths


def _render_fence(
    renderer: RendererProtocol,
    tokens: Sequence[Token],
    index: int,
    options: OptionsDict,
    env: EnvType,
) -> str:
    """A code block, highlighted only when its language was declared.

    **An unlabelled block is not guessed at.** `render/markdown.py`
    measured guessing against 262 unlabelled fences in a real corpus
    and got MySQL, GDScript, scdoc and Verilog for content that is
    plainly YAML and shell - `guess_lexer` scores against every lexer
    and so always answers, and on that corpus it was always wrong.
    """
    token = tokens[index]
    source = _source_attribute(token)
    language = token.info.strip().split()[0] if token.info.strip() else ""
    plain = f"<pre{source}><code>{_escaped(token.content)}</code></pre>\n"
    if not language:
        return plain
    try:
        lexer = get_lexer_by_name(language)
    except ClassNotFound:
        # A language kennis has no lexer for is still a declared
        # language, so it is not silently guessed at either.
        return plain
    highlighted = str(highlight(token.content, lexer, HtmlFormatter(nowrap=False)))
    return highlighted.replace(
        '<div class="highlight">', f'<div class="highlight"{source}>', 1
    )


def _render_link_open(
    renderer: RendererProtocol,
    tokens: Sequence[Token],
    index: int,
    options: OptionsDict,
    env: EnvType,
) -> str:
    """A link out of kennis opens a new tab that cannot reach back.

    Followed in place, it replaced the window with the outside site. The
    server's `Referrer-Policy: no-referrer` already keeps the site from
    learning which document linked to it (#433); `noreferrer` says so on
    the link as well. A link within the document is left as it was.
    """
    token = tokens[index]
    if urlparse(str(token.attrGet("href") or "")).scheme in _REMOTE_SCHEMES:
        token.attrSet("target", "_blank")
        token.attrSet("rel", "noopener noreferrer")
    # Composed here rather than by `renderToken`, which the renderer's
    # protocol does not declare; the href is already normalised by the
    # parser, and every value is escaped as the image's are.
    attributes = "".join(
        f' {name}="{_escaped(str(value))}"' for name, value in token.attrs.items()
    )
    return f"<a{attributes}>"


def is_arxiv_page_itself(address: str) -> bool:
    """Whether an image's address is an arXiv HTML page rather than a
    file: a figure arXiv's rendering lacks (#738), never worth asking for."""
    parsed = urlparse(address)
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "") in _ARXIV_HOSTS
        and not parsed.query
        and _ARXIV_PAGE.fullmatch(parsed.path) is not None
    )


def is_trusted(address: str, trusted_hosts: frozenset[str]) -> bool:
    """Whether a figure at `address` is held by a host the reader named.

    Over HTTPS only: the page's content policy admits a trusted host by
    that scheme, so a plain-HTTP figure would be drawn and then refused.
    """
    parsed = urlparse(address)
    return parsed.scheme == "https" and (parsed.hostname or "") in trusted_hosts


def _image_rule(
    *,
    load_remote_images: bool,
    figure_address: FigureAddress | None,
    trusted_hosts: frozenset[str],
) -> RenderRule:
    """The render rule for `![alt](src)`, per the two rules above."""

    def render_image(
        renderer: RendererProtocol,
        tokens: Sequence[Token],
        index: int,
        options: OptionsDict,
        env: EnvType,
    ) -> str:
        token = tokens[index]
        # `attrGet` is typed as returning a number too, because an
        # attribute can be one. A `src` cannot, and coercing is
        # honest where asserting the type would be a claim about
        # someone else's parser.
        source = str(token.attrGet("src") or "")
        alt = token.content
        parsed = urlparse(source)
        host = parsed.netloc
        if is_arxiv_page_itself(source):
            return _absent(
                short=IMAGE_NOT_IN_ARXIV_SHORT,
                reason=IMAGE_NOT_IN_ARXIV_HTML,
                issue=ARXIV_MISSING_FIGURES_ISSUE,
                alt=alt,
            )
        if parsed.scheme in _REMOTE_SCHEMES:
            if not (load_remote_images or is_trusted(source, trusted_hosts)):
                return _placeholder(f"{IMAGE_BLOCKED} {host}", alt)
            # Lazily, so opening a paper asks its host only for the
            # figures the reader comes near.
            return _framed(
                f'<img src="{_escaped(source)}" alt="{_escaped(alt)}" loading="lazy">',
                f"{IMAGE_UNLOADED} {host}",
                alt,
            )
        address = _held_address(token, figure_address)
        if address is not None:
            return _framed(
                f'<img class="figure" src="{_escaped(address)}" '
                f'alt="{_escaped(alt)}" loading="lazy">',
                IMAGE_UNSHOWN,
                alt,
            )
        # No file is held for it: a document converted before images were
        # kept, or an image removed by hand.
        return _placeholder(IMAGE_MISSING, alt)

    return render_image


def _framed(image: str, failure: str, alt: str) -> str:
    """An image in a frame that shows it is loading until `figures.js`
    says it arrived or failed, and the sentence for a failure (#735).

    A span, because a remote figure sits inside a paragraph; the frame
    is a block by the stylesheet. The image keeps its box while it loads,
    because lazy loading asks for an image only once its box nears the
    view.
    """
    described = f' <span class="role-muted">{_escaped(alt)}</span>' if alt else ""
    return (
        f'<span class="figure-frame" data-figure-state="loading">{image}'
        f'<span class="figure-failed" hidden>[{_escaped(failure)}]{described}</span>'
        "</span>"
    )


def _absent(*, short: str, reason: str, issue: str, alt: str) -> str:
    """A box where a figure would have been: an icon of a struck-through
    picture, and under it, inside the box, a short phrase and a link to
    the known issue that explains it (#738; Brian, 2026-12-03).

    The icon carries the name - the full `reason`, then the image's alt
    text - as its tooltip and what a screen reader says, since the
    stylesheet draws it. On the icon and not the box, because the box
    holds a link and an element named as an image hides its children.
    The alt text is not on the page: arXiv writes "Refer to caption"
    there, and the caption is under the box. Spans, because the image
    sits inside a paragraph; the stylesheet makes them blocks.
    """
    name = f"{reason} ({alt})" if alt else reason
    return (
        '<span class="figure-absent"><span class="figure-absent-box">'
        f'<span class="figure-absent-icon" role="img" title="{_escaped(name)}" '
        f'aria-label="{_escaped(name)}"></span>'
        f'<span class="figure-absent-reason">{_escaped(short)}<br>'
        f'<a href="{_escaped(issue)}" target="_blank" rel="noopener noreferrer">'
        f"{_escaped(KNOWN_ISSUE_LABEL)}</a></span>"
        "</span></span>"
    )


def _placeholder(reason: str, alt: str) -> str:
    """What stands where an image is not shown.

    The alt text is kept when there is one, because a converted paper
    writes "Refer to caption" there and that is more than nothing.
    """
    described = f' <span class="role-muted">{_escaped(alt)}</span>' if alt else ""
    return f'<p class="figure-placeholder">[{_escaped(reason)}]{described}</p>\n'


def _escaped(text: str) -> str:
    """HTML-escaped, including quotes, since this reaches attributes."""
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


__all__ = [
    "ARXIV_MISSING_FIGURES_ISSUE",
    "IMAGE_BLOCKED",
    "IMAGE_MISSING",
    "IMAGE_NOT_IN_ARXIV_HTML",
    "IMAGE_NOT_IN_ARXIV_SHORT",
    "IMAGE_UNLOADED",
    "IMAGE_UNSHOWN",
    "KNOWN_ISSUE_LABEL",
    "Band",
    "FigureAddress",
    "Heading",
    "MarkedRange",
    "PassageHtml",
    "RunHtml",
    "RunOf",
    "drawn_text",
    "headings_of",
    "is_arxiv_page_itself",
    "is_trusted",
    "marked_text",
    "passage_html",
    "query_pattern",
    "terms_of",
    "to_html",
]
