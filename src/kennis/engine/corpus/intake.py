"""Turning a source into markdown, whatever kind of source it is.

One dispatch covers every collection: a local file is classified by suffix and
converted according to its format, an http(s) URL is fetched and its HTML
converted, and anything else is passed back for a collection-specific resolver
- an arXiv identifier, a DOI, a `.bib` file - to make sense of. What differs
per collection is only the frontmatter block written on top and which
resolvers run first.

Text-shaped formats are read verbatim: a `.py` file's own bytes are already
the best representation of it, and running it through any converter would only
lose information. Binary document formats go to a `Converter`, which is an
opt-in extra rather than a hard dependency - it pulls model weights and wants
a GPU to be quick, which is too much to impose on someone who only ever adds
markdown notes.
"""

from __future__ import annotations

import hashlib
import re
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Final
from urllib.parse import urlparse

import httpx

from kennis import __version__
from kennis.engine.bounded import get_bounded
from kennis.engine.corpus.converters import (
    Converter,
    default_converter,
    require_converter,
)
from kennis.engine.corpus.schema import ConversionVia, SourceFormat

if TYPE_CHECKING:
    from kennis.engine.corpus.pages import PageReader, Reading
from kennis.engine.errors import ConversionFailed, SourceUnreadable

# Says what is asking and where to find out about it, as the
# documentation fetcher does, so a site's operator can see who is asking.
USER_AGENT: Final = (
    f"kennis-corpus-add/{__version__} (+https://github.com/kwazzi-jack/kennis)"
)
_REQUEST_TIMEOUT_SECONDS: Final = 30

# Suffix -> format. Anything not listed and not obviously binary is treated as
# code, on the reasoning that an unrecognised text file is far more often a
# config or source file than something kennis should refuse.
_MARKDOWN_SUFFIXES: Final = frozenset({".md", ".markdown", ".mdown"})
_TEXT_SUFFIXES: Final = frozenset({".txt", ".text", ".rst", ".org", ".log"})
_HTML_SUFFIXES: Final = frozenset({".html", ".htm", ".xhtml"})
_BINARY_SUFFIXES: Final[dict[str, SourceFormat]] = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".pptx": "pptx",
    ".xlsx": "xlsx",
}
_CODE_SUFFIXES: Final = frozenset(
    {
        ".py", ".pyi", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".c", ".h", ".cc",
        ".cpp", ".hpp", ".go", ".rs", ".java", ".kt", ".rb", ".sh", ".bash",
        ".zsh", ".fish", ".ps1", ".sql", ".r", ".jl", ".m", ".f90", ".f", ".pro",
        ".yaml", ".yml", ".json", ".toml", ".ini", ".cfg", ".conf", ".env",
        ".xml", ".csv", ".tsv", ".tex", ".bib", ".lua", ".pl", ".php", ".swift",
        ".scala", ".hs", ".ex", ".exs", ".vim", ".dockerfile", ".makefile",
    }
)  # fmt: skip

# Every suffix kennis has a converter for. This is the accept-list a directory
# walk works from, and it exists because `detect_format` below deliberately
# does not: asked about an unknown suffix it answers "code", which is right
# when a user named one file explicitly and vouched for it, and catastrophic
# when walking a directory. `read_text_file`'s encoding ladder ends in latin-1
# and so never fails, meaning a naive walk would ingest an ELF binary, a
# `.pyc` or a git pack file as a fenced block of mojibake, silently, and index
# it.
#
# Derived from the sets above rather than restated, so a format added to one
# of them is walkable without a second edit.
SUPPORTED_SUFFIXES: Final[frozenset[str]] = (
    _MARKDOWN_SUFFIXES
    | _TEXT_SUFFIXES
    | _HTML_SUFFIXES
    | _CODE_SUFFIXES
    | frozenset(_BINARY_SUFFIXES)
)

# The formats that cannot be read as text and must go through a converter.
BINARY_FORMATS: Final[frozenset[SourceFormat]] = frozenset(_BINARY_SUFFIXES.values())

# Tried in order when a text file is not valid UTF-8. Latin-1 never fails, so
# it terminates the ladder and guarantees a text file is always readable
# rather than crashing the whole batch on one stray byte.
#
# `utf-8-sig` comes *first*, not after `utf-8`. It decodes BOM-less UTF-8
# identically, so nothing is lost by preferring it - whereas the other order
# makes it unreachable, because plain `utf-8` decodes a BOM successfully as a
# leading U+FEFF rather than failing. The character then survives into the
# document's first line, and from there into its title and its filename.
_TEXT_ENCODINGS: Final = ("utf-8-sig", "utf-8", "cp1252", "latin-1")
_BINARY_PROBE_BYTES: Final = 8000

# Fenced-block languages worth labelling, so a code note's fence carries the
# highlighting hint a reader - or a model - expects.
_FENCE_LANGUAGES: Final[dict[str, str]] = {
    ".py": "python", ".js": "javascript", ".ts": "typescript", ".sh": "bash",
    ".bash": "bash", ".yaml": "yaml", ".yml": "yaml", ".json": "json",
    ".toml": "toml", ".sql": "sql", ".c": "c", ".cpp": "cpp", ".go": "go",
    ".rs": "rust", ".java": "java", ".rb": "ruby", ".r": "r", ".jl": "julia",
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Converted:
    """One source turned into markdown, with everything `source` needs."""

    markdown: str
    via: ConversionVia
    format: SourceFormat
    origin: str
    sha256: str | None = None
    # The source bytes, retained only when the caller asked to keep them.
    original_bytes: bytes | None = None
    original_name: str | None = None
    # A title the source suggested (a leading H1, a page's <title>); the
    # caller falls back to this when it was given no title of its own.
    suggested_title: str | None = None
    # The name the source file had, without its extension. None for anything
    # that came from a URL, an arXiv fetch or text typed at the command line,
    # because there is no filename there to carry.
    #
    # Separate from `suggested_title` rather than folded into its fallback
    # order, because the two answer different questions: what the document is
    # *called* and what it is *about*. A note a person wrote and named wants
    # the first; a converted paper wants the second. Concern #189.
    source_name: str | None = None
    # The converter's variant when a converter made the markdown
    # (`Converter.variant`), which `source.quality` records.
    quality: str | None = None
    # The images `markdown` links, by the name it links them under. Only a
    # converter produces any (`ConversionBatch.images`), so this is empty
    # for everything read as text. Written beside the document, which is
    # then a directory; with none, the document stays a single file (#134).
    images: Mapping[str, bytes] = field(default_factory=dict)
    # The reader of web pages that produced the markdown, and the API or
    # library version it used (`pages.READERS`); None for anything not read
    # from a web page. `source.reader` and `source.reader_version`.
    reader: str | None = None
    reader_version: str | None = None
    # What the reader saw that suggests the markdown is not the whole
    # document, each a sentence; the add warns with them (#87).
    doubts: tuple[str, ...] = ()


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def looks_like_url(identifier: str) -> bool:
    return urlparse(identifier).scheme in ("http", "https")


def is_supported_suffix(path: Path, extra: Sequence[str] = ()) -> bool:
    """Whether a directory walk should pick `path` up.

    `extra` is the user's own additional file types, added rather than
    substituted: the common need is one more extension - an `.ipynb`, a house
    format - not a replacement for the sixty kennis already knows.
    """
    suffix = path.suffix.lower()
    if not suffix:
        # No extension at all. A `Makefile` is real text, but so is every
        # extensionless binary, and a walk cannot tell them apart by name.
        return False
    return suffix in SUPPORTED_SUFFIXES or suffix in {
        item.lower() if item.startswith(".") else f".{item.lower()}" for item in extra
    }


def detect_format(path: Path) -> SourceFormat:
    """Classify a local file by suffix.

    Suffix rather than content sniffing: the formats that matter here are
    already unambiguous by extension, and a wrong guess on a binary file is
    caught by the converter anyway.
    """
    suffix = path.suffix.lower()
    if suffix in _BINARY_SUFFIXES:
        return _BINARY_SUFFIXES[suffix]
    if suffix in _MARKDOWN_SUFFIXES:
        return "markdown"
    if suffix in _HTML_SUFFIXES:
        return "html"
    if suffix in _TEXT_SUFFIXES:
        return "text"
    return "code"


def read_text_file(path: Path) -> str:
    """Read a text file, trying progressively more forgiving encodings.

    Reading with utf-8 alone is how a non-UTF-8 file surfaces a raw
    `UnicodeDecodeError` as a command's error message. Binary formats never
    reach here, but a text file written on a Windows box still might not be
    UTF-8.
    """
    try:
        data = path.read_bytes()
    except OSError as error:
        raise SourceUnreadable(f"could not read '{path}': {error}") from error
    # The ladder ends in latin-1, which decodes any bytes at all, so without
    # this an image named as a note became a fenced block of its bytes
    # (#716). No encoding the ladder reads writes a NUL byte and every image
    # header holds one; git asks the same question of the same 8000 bytes.
    if b"\x00" in data[:_BINARY_PROBE_BYTES]:
        raise SourceUnreadable(
            f"'{path.name}' is not text, so it cannot be kept as written; kennis "
            "converts PDF, DOCX, PPTX and XLSX files and reads text ones"
        )
    for encoding in _TEXT_ENCODINGS:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        # What universal newlines would have done had this been opened as
        # text. Decoding bytes does none of it, so a CRLF source carried
        # `\r` into `Document.body` on every platform (#403).
        return text.replace("\r\n", "\n").replace("\r", "\n")
    raise SourceUnreadable(f"could not decode '{path}' as text in any known encoding")


# Inline markdown a heading may carry that a title should not. Converters vary
# in how much emphasis they preserve - MinerU renders a bold DOCX heading as
# `# **Title**` - and the markers would otherwise reach the title field, and
# from there every search hit, every listing line, and the filename.
_MARKDOWN_INLINE: Final = (
    re.compile(r"\[([^\]]+)\]\([^)]*\)"),  # [text](url)
    re.compile(r"\*\*(.+?)\*\*"),
    re.compile(r"__(.+?)__"),
    re.compile(r"\*(.+?)\*"),
    re.compile(r"`(.+?)`"),
)


def strip_markdown_inline(text: str) -> str:
    """Reduce one line of markdown to its plain text.

    Deliberately narrow: it unwraps emphasis and link syntax and nothing else,
    so an identifier like `snake_case_name`, whose underscores are not a
    matched pair around the whole word, survives intact.
    """
    cleaned = text
    for pattern in _MARKDOWN_INLINE:
        cleaned = pattern.sub(r"\1", cleaned)
    # Unmatched markers - a heading of literally `****` - survive the patterns
    # above, since each needs a pair with content between. Trimming them from
    # the ends leaves nothing, which the caller reads as "no usable title".
    return cleaned.strip(" *_`\t")


def title_from_markdown(markdown: str, fallback: str) -> str:
    """The document's own title, from its first top-level heading."""
    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            title = strip_markdown_inline(stripped[2:])
            if title:
                return title
    return fallback


def convert_html(html: str, *, base_url: str | None = None) -> str:
    """Generic HTML to markdown for a whole page: a saved `.html` file, or
    the last resort for a fetched page nothing better reads.

    Not structure-aware: a known documentation renderer has a container worth
    selecting, and that belongs to the fetcher that knows which renderer it is
    talking to; a fetched page goes to `pages.READERS` first. This strips
    chrome tags instead. `base_url` makes relative links absolute, which a
    page fetched from an address needs and a saved file has nothing to
    resolve against.
    """
    from kennis.engine.corpus.pages.tidy import parsed, whole_page_markdown

    return whole_page_markdown(parsed(html), base_url)


def html_title(html: str) -> str | None:
    from bs4 import BeautifulSoup

    title_tag = BeautifulSoup(html, "html.parser").find("title")
    if title_tag is None or not title_tag.text.strip():
        return None
    return " ".join(title_tag.text.split())


# Files staged from an upload, by resolved path, each with the name it was
# sent under. Set for the length of one add by the front end that staged
# them, so the document says it was uploaded rather than naming a temporary
# file that is gone once the add is.
_UPLOADED: ContextVar[Mapping[Path, str] | None] = ContextVar("uploaded", default=None)


@contextmanager
def uploaded_as(names: Mapping[Path, str]) -> Iterator[None]:
    """Within this, a file in `names` is recorded as `upload:<its name>`."""
    token = _UPLOADED.set({path.resolve(): name for path, name in names.items()})
    try:
        yield
    finally:
        _UPLOADED.reset(token)


def _origin_of_file(path: Path) -> str:
    """`path:` and not a bare path. Design section 4 makes `source.from` a
    scheme plus a value, and the recoverability table keys on the scheme:
    it is how `corpus status` counts the documents that cannot be
    refetched, which is the number a user wants before trusting a backup.
    A bare path has no scheme to read."""
    sent = (_UPLOADED.get() or {}).get(path.resolve())
    return f"upload:{sent}" if sent is not None else f"path:{path}"


def convert_local_file(
    path: Path,
    *,
    converter: Converter | None = None,
    keep_original: bool = False,
    prepared_markdown: str | None = None,
    prepared_images: Mapping[str, bytes] | None = None,
) -> Converted:
    """Convert one local file of any supported format into markdown.

    `prepared_markdown` is output an earlier batch already produced for this
    path, and `prepared_images` the images that markdown links. Supplying
    them is what keeps a batched conversion from being repeated a document
    at a time; they are ignored for the formats the converter never sees.
    """
    source_format = detect_format(path)
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise SourceUnreadable(f"could not read '{path}': {error}") from error

    via: ConversionVia
    images: Mapping[str, bytes] = {}
    quality: str | None = None
    if source_format in BINARY_FORMATS:
        chosen = converter or default_converter()
        if prepared_markdown is None:
            markdown, images = _convert_binary(path, chosen)
        else:
            markdown, images = prepared_markdown, prepared_images or {}
        via = "mineru"
        # An empty variant names nothing, so it is not written as a quality.
        quality = chosen.variant or None
    elif source_format == "html":
        markdown = convert_html(read_text_file(path))
        via = "html"
    elif source_format == "code":
        language = _FENCE_LANGUAGES.get(path.suffix.lower(), "")
        body = read_text_file(path)
        # Fenced so the chunker treats it as one block rather than reflowing
        # it as prose, and so a reader can tell code from commentary.
        markdown = f"# {path.name}\n\n```{language}\n{body.rstrip()}\n```\n"
        via = "verbatim"
    else:
        markdown = read_text_file(path)
        via = "verbatim"

    return Converted(
        markdown=markdown,
        via=via,
        format=source_format,
        origin=_origin_of_file(path),
        sha256=sha256_of(raw),
        original_bytes=raw if keep_original else None,
        original_name=path.name if keep_original else None,
        suggested_title=title_from_markdown(markdown, path.stem),
        source_name=path.stem,
        quality=quality,
        images=images,
    )


def _convert_binary(
    path: Path, converter: Converter
) -> tuple[str, Mapping[str, bytes]]:
    """One binary document through the converter, on its own: its markdown
    and the images that links.

    The batched path is `prepared_markdown`; this is the single-document
    fallback, and it pays the converter's whole startup cost for one file.
    """
    require_converter(converter, [path])
    batch = converter.convert([path])
    markdown = batch.markdown.get(path)
    if markdown is None:
        raise ConversionFailed(_nothing_produced(path, batch.failure_reason))
    return markdown, batch.images.get(path, {})


def _nothing_produced(path: Path, reason: str | None) -> str:
    """Why one document came back with nothing.

    `reason` is the converter's own wording when the process itself failed;
    without one the document simply produced no output, which is what an
    empty, encrypted or unsupported file looks like from here.
    """
    if reason:
        return f"could not convert '{path.name}': {reason}"
    return (
        f"no markdown was produced for '{path.name}'. "
        f"The file may be empty, encrypted, or an unsupported variant."
    )


# What a server's content type means for conversion. Keyed on the bare type,
# with parameters like `; charset=utf-8` stripped before the lookup.
_URL_BINARY_TYPES: Final[dict[str, str]] = {
    "application/pdf": ".pdf",
    "application/x-pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": (
        ".docx"
    ),
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": (
        ".pptx"
    ),
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
}
_URL_HTML_TYPES: Final[frozenset[str]] = frozenset(
    {"text/html", "application/xhtml+xml"}
)
_URL_TEXT_TYPES: Final[frozenset[str]] = frozenset(
    {"text/markdown", "text/x-markdown", "text/plain"}
)
# What a server says when it does not know or will not commit.
_URL_UNCOMMITTED_TYPES: Final[frozenset[str]] = frozenset(
    {"application/octet-stream", "binary/octet-stream", ""}
)


def convert_url(
    url: str, *, keep_original: bool = False, client: httpx.Client | None = None
) -> Converted:
    """Fetch one URL and convert whatever came back.

    **The content type decides, not the suffix.** A local path is a name the
    user typed and vouched for; a URL is a request whose answer only the
    server knows, and a link ending `.pdf` that returns an HTML paywall page
    is the common case rather than the exotic one. This used to run
    `convert_html` over `response.text` whatever arrived, so a URL serving a
    PDF stored `%PDF-1.4 ...` as the document body, labelled `via: html`, and
    indexed it.

    **A web page goes to the readers in `pages.READERS`**, which know a
    platform's API or a forge's raw files, follow a landing page to its
    document, and otherwise take the page's article (#87).

    `client` is supplied by the caller so a test can hand over a transport
    that never touches the network; left out, one is built and closed here.
    """
    owned = client is None
    active = client or httpx.Client(
        headers={"User-Agent": USER_AGENT}, follow_redirects=True
    )
    try:
        return _read_address(url, active, keep_original, may_follow=True)
    finally:
        if owned:
            active.close()


def _read_address(
    url: str, client: httpx.Client, keep_original: bool, *, may_follow: bool
) -> Converted:
    """`convert_url` with its client: the readers that know the address
    first, then the fetch, then what arrived.

    `may_follow` is False for an address a reader led to, so a landing
    page is followed to its document and no further.
    """
    from kennis.engine.corpus.pages import READERS

    doubts: list[str] = []
    for reader in READERS:
        reading = reader.by_address(url, client)
        taken = _taken(url, reader, reading, client, keep_original, may_follow, doubts)
        if taken is not None:
            return taken

    try:
        response = get_bounded(client, url, timeout=_REQUEST_TIMEOUT_SECONDS)
        response.raise_for_status()
    except httpx.HTTPError as error:
        raise SourceUnreadable(f"could not fetch '{url}': {error}") from error

    declared = response.headers.get("content-type", "").split(";")[0].strip().lower()
    suffix = _binary_suffix_for(declared, response.content)
    if suffix is not None:
        return _converted_download(url, response.content, suffix, keep_original)
    if declared in _URL_TEXT_TYPES and _url_suffix(url) not in _READ_AS_FILES:
        return _converted_text(url, response, keep_original)
    as_file = _text_suffix_for(url, declared)
    if as_file is not None:
        return _converted_download(url, response.content, as_file, keep_original)
    if declared in _URL_HTML_TYPES or declared in _URL_UNCOMMITTED_TYPES:
        return _read_page(
            url, response, client, keep_original, may_follow=may_follow, doubts=doubts
        )
    raise SourceUnreadable(
        f"'{url}' answered with '{declared}', which kennis has no converter "
        f"for. Download it yourself and add the file instead."
    )


# Text a server labels with an `application/` type of its own. Every
# `text/` type but HTML is text already.
_URL_TEXTUAL_APPLICATION_TYPES: Final[frozenset[str]] = frozenset(
    {
        "application/x-tex",
        "application/x-latex",
        "application/x-rst",
        "application/x-bibtex",
        "application/json",
        "application/x-yaml",
        "application/yaml",
        "application/toml",
        "application/x-sh",
        "application/x-python",
    }
)
# The text a downloaded file is converted as its own suffix says, as the same
# file on disk would be: `.tex` and source code fenced, `.rst` as text.
_READ_AS_FILES: Final = (_TEXT_SUFFIXES | _CODE_SUFFIXES) - {".txt", ".text"}


def names_a_file(url: str) -> bool:
    """Whether `url` ends in a file kennis reads - a PDF, a markdown or a
    source file - rather than a page or a site."""
    suffix = _url_suffix(url)
    return suffix in SUPPORTED_SUFFIXES and suffix not in _HTML_SUFFIXES


def _url_suffix(url: str) -> str:
    return Path(urlparse(url).path).suffix.lower()


def _text_suffix_for(url: str, declared: str) -> str | None:
    """The suffix a text file at `url` is converted under, or None when
    what arrived is not a text file kennis reads.

    The address's own suffix when kennis knows it, so a downloaded `.tex`
    is read as a local one is; a server that will not say what it sent is
    believed only for a suffix like that. Refused before: anything but
    markdown, plain text and HTML, which turned away a LaTeX source or a
    reStructuredText page served as what it is.
    """
    suffix = _url_suffix(url)
    textual = (
        declared.startswith("text/") and declared not in _URL_HTML_TYPES
    ) or declared in _URL_TEXTUAL_APPLICATION_TYPES
    if suffix in _READ_AS_FILES and (textual or declared in _URL_UNCOMMITTED_TYPES):
        return suffix
    if textual:
        return ".txt"
    return None


def _binary_suffix_for(declared: str, content: bytes) -> str | None:
    """The file suffix a downloaded body should be converted as, if any.

    Falls back to sniffing the first bytes when the server declined to
    commit: `application/octet-stream` for a PDF is common enough that
    trusting the header alone would send real PDFs to the HTML converter.
    """
    if declared in _URL_BINARY_TYPES:
        return _URL_BINARY_TYPES[declared]
    if declared in _URL_UNCOMMITTED_TYPES and content.startswith(b"%PDF"):
        return ".pdf"
    return None


def _converted_download(
    url: str, content: bytes, suffix: str, keep_original: bool
) -> Converted:
    """A fetched binary, converted by the same path a local one takes.

    Written to a temporary file because `convert_local_file` and the
    converter behind it both work on paths - MinerU is a subprocess and
    cannot be handed bytes. The file is removed even when conversion raises,
    so a failed fetch leaves nothing behind.
    """
    with tempfile.TemporaryDirectory(prefix="kennis-fetch-") as scratch:
        downloaded = Path(scratch) / f"download{suffix}"
        downloaded.write_bytes(content)
        converted = convert_local_file(downloaded, keep_original=keep_original)

    return replace(
        converted,
        # The URL, not the temporary path that no longer exists: `source.from`
        # is what says whether a document could be fetched again.
        origin=f"url:{url}",
        original_name=Path(urlparse(url).path).name or f"download{suffix}"
        if keep_original
        else None,
        suggested_title=converted.suggested_title
        or title_from_markdown(converted.markdown, urlparse(url).netloc or url),
    )


def _converted_text(
    url: str, response: httpx.Response, keep_original: bool
) -> Converted:
    """Markdown or plain text, taken as it is.

    Running an HTML converter over markdown strips nothing and mangles what
    it does not understand, so the only correct thing to do is nothing.
    """
    markdown = response.text
    return Converted(
        markdown=markdown,
        via="verbatim",
        format="markdown",
        origin=f"url:{url}",
        sha256=sha256_of(response.content),
        original_bytes=response.content if keep_original else None,
        original_name="original.md" if keep_original else None,
        suggested_title=title_from_markdown(markdown, urlparse(url).netloc or url),
    )


def _read_page(
    url: str,
    response: httpx.Response,
    client: httpx.Client,
    keep_original: bool,
    *,
    may_follow: bool,
    doubts: list[str],
) -> Converted:
    """A fetched HTML page, offered to each reader that knows a page by
    its markup; the last of them always answers."""
    from kennis.engine.corpus.pages import READERS, FetchedPage, is_script_shell
    from kennis.engine.corpus.pages.tidy import parsed

    page = FetchedPage(
        url=str(response.url),
        content=response.content,
        text=response.text,
        document=parsed(response.text),
    )
    if is_script_shell(page.document):
        raise SourceUnreadable(
            f"'{url}' is a page its JavaScript draws, and holds no text "
            "without it. Save the page from a browser and add the file, or "
            "add a version of the document that is not an application."
        )
    for reader in READERS:
        reading = reader.by_page(page, client)
        taken = _taken(
            url,
            reader,
            reading,
            client,
            keep_original,
            may_follow,
            doubts,
            fallback_title=html_title(response.text),
        )
        if taken is not None:
            return taken
    raise SourceUnreadable(f"no reader read '{url}'")


def _taken(
    url: str,
    reader: PageReader,
    reading: Reading | None,
    client: httpx.Client,
    keep_original: bool,
    may_follow: bool,
    doubts: list[str],
    *,
    fallback_title: str | None = None,
) -> Converted | None:
    """What one reader's answer makes of the address, or None to go on to
    the next reader. A refusal is kept as a doubt; a link that cannot be
    followed, or may not be, is passed over."""
    from kennis.engine.corpus.pages import Declined, FollowLink

    if reading is None:
        return None
    if isinstance(reading, Declined):
        doubts.append(reading.reason)
        return None
    if isinstance(reading, FollowLink):
        if not may_follow:
            return None
        try:
            followed = _read_address(
                reading.url, client, keep_original, may_follow=False
            )
        except SourceUnreadable:
            return None
        return replace(
            followed,
            origin=f"url:{url}",
            reader=reader.name,
            reader_version=reader.version,
            doubts=(*doubts, *followed.doubts),
        )
    host = urlparse(url).netloc or url
    return Converted(
        markdown=reading.markdown,
        via="html",
        format="html",
        origin=f"url:{url}",
        sha256=sha256_of(reading.content),
        original_bytes=reading.content if keep_original else None,
        original_name="original.html" if keep_original else None,
        suggested_title=reading.title
        or title_from_markdown(reading.markdown, fallback_title or host),
        reader=reader.name,
        reader_version=reader.version,
        doubts=(*doubts, *reading.doubts),
    )
