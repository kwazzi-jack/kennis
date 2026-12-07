"""What a paper is, asked of the place that issued its identifier.

An arXiv identifier is asked of arXiv, and a DOI of its registry through
doi.org (Brian, 2026-10-26). The answer upgrades a citekey from a
title-derived one to a real author-and-year key, so a paper given by its
identifier alone needs no citekey from the person.

**Every failure degrades to None rather than raising.** The identifier is
already in hand by the time either call is made, and the identifier is the
part that prevents the same paper landing twice; refusing to add a document
because arXiv was unreachable would trade a small loss for a total one.

A bibcode is never described here. That needs the ADS API and a key, which
kennis deliberately does not ask anyone for.
"""

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from typing import Final

import httpx

from kennis.engine.cancelling import pause
from kennis.engine.courtesy import get_politely
from kennis.engine.literature.entry_types import entry_type_of_csl
from kennis.engine.literature.identifiers import normalize_arxiv_id
from kennis.engine.literature.names import joined_names, protected

_ATOM_API: Final = "https://export.arxiv.org/api/query"
# A paper's own page, which carries its metadata in `citation_*` meta tags.
_ABS_PAGE: Final = "https://arxiv.org/abs/"
_ATOM_NAMESPACE: Final = {"atom": "http://www.w3.org/2005/Atom"}
# doi.org hands a request asking for CSL-JSON to the registry that issued
# the DOI - Crossref, DataCite, mEDRA - so one address describes them all.
_DOI_RESOLVER: Final = "https://doi.org/"
_CSL_JSON: Final = "application/vnd.citationstyles.csl+json"
_USER_AGENT: Final = "kennis-literature"
_REQUEST_TIMEOUT_SECONDS: Final = 30
# Crossref, which answers most DOIs behind doi.org's redirect, puts an
# anonymous request in its public pool: `x-concurrency-limit: 1`,
# `x-rate-limit-limit: 5` a `1s` interval (measured 2026-10-28). kennis paces
# by the origin it asks, doi.org, which names no `Crawl-delay`, so a caller
# looking up several DOIs keeps them one at a time and this far apart (#561).
DOI_LOOKUP_SPACING_SECONDS: Final = 0.2
# A refusal that says "not now" - 429, or the registry failing - is asked
# once more after `Retry-After`, else this long; a longer wait is cut to the
# bound, because an update waiting an hour on one paper is worse than one
# paper left undescribed.
RETRY_WAIT_SECONDS: Final = 1.0
MAX_RETRY_WAIT_SECONDS: Final = 10.0

_logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PaperMetadata:
    """What the place that issued a paper's identifier says it is."""

    title: str
    authors: str
    year: str
    # What the registry says the document is, as biblatex names it (#728).
    # None where it said nothing, and for arXiv, which says nothing.
    entry_type: str | None = None


@dataclass(frozen=True, slots=True)
class UnknownToArxiv:
    """arXiv's abs page answered 404 for the identifier: it holds no paper
    by it (trial 12.6, #723). Distinct from None, which is no answer -
    arXiv busy, refused or unreachable - where the paper may well exist."""

    arxiv_id: str


def lookup_arxiv_metadata(
    arxiv_id: str, *, client: httpx.Client | None = None
) -> PaperMetadata | UnknownToArxiv | None:
    """Title, authors and year for `arxiv_id`, `UnknownToArxiv` when arXiv
    says it has no such paper, or None if they cannot be had.

    `client` is supplied by the caller so a test hands over a transport that
    never touches the network; left out, one is built and closed here.

    The Atom API is asked first. When it fails for any reason, the paper's
    abs page is asked instead (#288): arxiv.org has served it while the API
    refused the same query, which left papers with no authors or year and
    no way to repair them (#283, #287). One extra request, and only on the
    path that has already failed.

    **Both through `courtesy`, so each host's robots.txt decides** (#492).
    On 2026-10-18 `export.arxiv.org` disallowed everything, so the API is
    refused without being asked and the abs page is what answers.
    """
    owned = client is None
    active = client or httpx.Client(headers={"User-Agent": _USER_AGENT})
    try:
        return _from_atom(arxiv_id, active) or _from_abs_page(arxiv_id, active)
    finally:
        if owned:
            active.close()


def lookup_doi_metadata(
    doi: str, *, client: httpx.Client | None = None
) -> PaperMetadata | None:
    """Title, authors and year for `doi` from its registry, or None.

    One GET of the DOI at doi.org asking for CSL-JSON, which is the
    citation format every registry behind doi.org answers in. **The answer
    must be the paper asked for**, as an arXiv entry must: a DOI is
    compared without case, because registries store it upper case.
    Authors are written `Family, Given`, as BibTeX reads them and a citekey
    takes the part before the comma; a collaboration is its `literal`. The
    year is the issue's (`published-print`), else when it was issued: a
    journal paper is cited by its volume's year, and online-first runs a
    year ahead of print often enough to matter.
    """
    owned = client is None
    active = client or httpx.Client(headers={"User-Agent": _USER_AGENT})
    try:
        answer = _csl_for(doi, active)
    finally:
        if owned:
            active.close()
    if answer is None:
        return None
    if not isinstance(answer, dict) or str(answer.get("DOI", "")).lower() != (
        doi.lower()
    ):
        _logger.warning("doi.org's answer for %s is not that paper", doi)
        return None
    title = _first_text(answer.get("title"))
    if not title:
        _logger.warning("doi.org's answer for %s has no title", doi)
        return None
    subtitle = _first_text(answer.get("subtitle"))
    return PaperMetadata(
        title=_with_subtitle(" ".join(title.split()), " ".join(subtitle.split())),
        authors=joined_names(
            [protected(name) for name in _csl_names(answer.get("author"))]
        ),
        year=_csl_year(answer),
        entry_type=(
            entry_type_of_csl(csl_type)
            if isinstance(csl_type := answer.get("type"), str) and csl_type
            else None
        ),
    )


# A subtitle that numbers the paper in a series: `I. A full-sky Jones
# formalism`, `Part II: Arrays`, `Paper III`.
_PART: Final = re.compile(r"(?:[IVXLC]+|\d+)\.\s|(?:Part|Paper)\s", re.IGNORECASE)


def _with_subtitle(title: str, subtitle: str) -> str:
    """The title as the paper prints it: Crossref keeps a subtitle apart,
    and RIME I's part, "I. A full-sky Jones formalism", is one (Brian's
    trial, 2026-11-25). After a part number a full stop, as a series prints
    it; after a title already ending in punctuation a space; otherwise a
    colon, the usual way a subtitle is written."""
    if not subtitle:
        return title
    if title.endswith((".", ":", "?", "!")):
        return f"{title} {subtitle}"
    if _PART.match(subtitle):
        return f"{title}. {subtitle}"
    return f"{title}: {subtitle}"


def _csl_for(doi: str, client: httpx.Client) -> object | None:
    """The registry's CSL-JSON for `doi`, asked at most twice, or None with
    the reason logged. Only a refusal that says "not now" is asked again; a
    404 is the registry's answer and is not."""
    for attempt in (1, 2):
        try:
            response = get_politely(
                client,
                f"{_DOI_RESOLVER}{doi}",
                user_agent=_USER_AGENT,
                headers={"Accept": _CSL_JSON},
                follow_redirects=True,
                timeout=_REQUEST_TIMEOUT_SECONDS,
            )
        except httpx.TransportError as error:
            reason = type(error).__name__
            retry_after = None
        except httpx.HTTPError as error:
            _logger.warning("doi.org could not be asked for %s: %s", doi, error)
            return None
        else:
            if response.is_success:
                try:
                    answer: object = json.loads(response.text)
                except ValueError:
                    _logger.warning("doi.org's answer for %s is not JSON", doi)
                    return None
                return answer
            reason = f"HTTP {response.status_code}"
            if response.status_code != 429 and response.status_code < 500:
                _logger.warning("doi.org answered %s for %s", reason, doi)
                return None
            retry_after = response.headers.get("retry-after")
        if attempt == 1:
            pause(_retry_wait(retry_after))
    _logger.warning("doi.org answered %s for %s, twice", reason, doi)
    return None


def _retry_wait(retry_after: str | None) -> float:
    """`Retry-After` in seconds, bounded; its date form is not read."""
    if retry_after is not None and retry_after.strip().isdigit():
        return min(float(retry_after.strip()), MAX_RETRY_WAIT_SECONDS)
    return RETRY_WAIT_SECONDS


def _first_text(value: object) -> str:
    """A CSL string field, which some registries send as a list."""
    if isinstance(value, list):
        value = value[0] if value else ""
    return value if isinstance(value, str) else ""


def _csl_names(authors: object) -> list[str]:
    names: list[str] = []
    for author in authors if isinstance(authors, list) else []:
        if not isinstance(author, dict):
            continue
        # `split()` also takes the no-break spaces Crossref puts inside
        # names (`de<NBSP>Blok`), which would otherwise reach a pack file.
        family = " ".join(_first_text(author.get("family")).split())
        given = " ".join(_first_text(author.get("given")).split())
        literal = " ".join(_first_text(author.get("literal")).split())
        if family and given:
            names.append(f"{family}, {given}")
        elif family:
            # Crossref sends an organisation as a family name with no given
            # one (`The CASA Team`, #562); braced, it is cited whole rather
            # than by its last word. A person registered without a given
            # name and with a family of several words is braced too.
            names.append(f"{{{family}}}" if " " in family else family)
        elif literal:
            names.append(literal)
    return names


def _csl_year(answer: dict[str, object]) -> str:
    for field in ("published-print", "issued"):
        dated = answer.get(field)
        parts = dated.get("date-parts") if isinstance(dated, dict) else None
        if isinstance(parts, list) and parts and isinstance(parts[0], list):
            year = parts[0][0] if parts[0] else None
            if isinstance(year, int):
                return str(year)
    return ""


def _from_atom(arxiv_id: str, client: httpx.Client) -> PaperMetadata | None:
    entry = _entry({"id_list": arxiv_id, "max_results": "1"}, client=client)
    if entry is None:
        return None
    # The entry must be the paper asked for. arXiv answers a malformed id
    # with HTTP 200 and an entry titled "Error" by "arXiv api core", and that
    # was written as the paper's metadata, with the citekey `coreError`.
    answered = entry.find("atom:id", _ATOM_NAMESPACE)
    if answered is None or normalize_arxiv_id(answered.text or "") != (
        normalize_arxiv_id(arxiv_id) or arxiv_id
    ):
        return None

    title_element = entry.find("atom:title", _ATOM_NAMESPACE)
    if title_element is None or not title_element.text:
        return None
    published = entry.find("atom:published", _ATOM_NAMESPACE)

    return PaperMetadata(
        # arXiv wraps a long title across lines in its Atom output.
        title=" ".join(title_element.text.split()),
        authors=joined_names([protected(name) for name in _author_names(entry)]),
        year=published.text[:4] if published is not None and published.text else "",
    )


def _from_abs_page(
    arxiv_id: str, client: httpx.Client
) -> PaperMetadata | UnknownToArxiv | None:
    """Title, authors and year from the `citation_*` meta tags of the
    paper's abs page, `UnknownToArxiv` for a 404, or None.

    The Highwire convention, which Google Scholar indexes, so arXiv keeps
    it. Authors are kept as arXiv writes them there, `Surname, Given`:
    BibTeX reads that form, and a citekey takes the part before the comma.
    """
    from bs4 import BeautifulSoup

    try:
        response = get_politely(
            client,
            f"{_ABS_PAGE}{arxiv_id}",
            user_agent=_USER_AGENT,
            timeout=_REQUEST_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError:
        return None
    # arXiv's own answer for an identifier it has no paper by: "Article
    # identifier not recognized". The one status that says the paper does
    # not exist; any other failure says only that no answer came.
    if response.status_code == 404:
        return UnknownToArxiv(arxiv_id=arxiv_id)
    if response.is_error:
        return None
    # Anything but a page is not the paper's page, whatever it holds.
    if "html" not in response.headers.get("content-type", ""):
        return None

    soup = BeautifulSoup(response.text, "html.parser")

    def tagged(name: str) -> list[str]:
        return [
            " ".join(str(tag.get("content", "")).split())
            for tag in soup.find_all("meta", attrs={"name": name})
        ]

    # The page must be the paper asked for, as the feed's entry must.
    answered = tagged("citation_arxiv_id")
    if not answered or normalize_arxiv_id(answered[0]) != (
        normalize_arxiv_id(arxiv_id) or arxiv_id
    ):
        return None
    titles = [title for title in tagged("citation_title") if title]
    if not titles:
        return None
    dates = tagged("citation_date")
    return PaperMetadata(
        title=titles[0],
        authors=joined_names(
            [protected(name) for name in tagged("citation_author") if name]
        ),
        year=dates[0][:4] if dates and dates[0][:4].isdigit() else "",
    )


def _entry(
    params: dict[str, str], *, client: httpx.Client | None
) -> ElementTree.Element | None:
    """The first entry of one Atom query, or None for any reason at all."""
    owned = client is None
    active = client or httpx.Client(headers={"User-Agent": _USER_AGENT})
    try:
        response = get_politely(
            active,
            _ATOM_API,
            user_agent=_USER_AGENT,
            params=params,
            timeout=_REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
    except httpx.HTTPError:
        return None
    finally:
        if owned:
            active.close()

    try:
        root = ElementTree.fromstring(response.text)
    except ElementTree.ParseError:
        return None
    entry = root.find("atom:entry", _ATOM_NAMESPACE)
    if entry is None:
        return None
    # An error is reported as an entry: `<id>http://arxiv.org/api/errors#...`.
    identifier = entry.find("atom:id", _ATOM_NAMESPACE)
    if identifier is not None and "/api/errors" in (identifier.text or ""):
        return None
    return entry


def _author_names(entry: ElementTree.Element) -> list[str]:
    names: list[str] = []
    for author in entry.findall("atom:author", _ATOM_NAMESPACE):
        name = author.find("atom:name", _ATOM_NAMESPACE)
        if name is not None and name.text:
            names.append(name.text.strip())
    return names
