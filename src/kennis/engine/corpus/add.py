"""Getting documents into the corpus.

Notes are the base case of ingestion: anything text-bearing goes in, a
surrogate identifier and a content digest are the whole of its identity, and
there is no natural key to establish. Literature and docs are the same path
with processing layered on top, which is why this module holds the order of
work and they will hold only what they add to it.

**The order of work is the design.**

1. Arguments are expanded into concrete inputs. What a directory walk declined
   is reported, not dropped.
2. The collection is walked **once** into a uniqueness record. Per document it
   would be quadratic, because walking a collection parses every document in
   it.
3. Every local binary file is **hashed and compared against the collection
   before anything is converted**. Re-adding a folder of fifty PDFs then costs
   fifty file reads instead of fifty conversions whose results are thrown
   away. Detecting the duplicate afterwards is correct and expensive; the
   ordering is the whole point.
4. What survives is converted in **runs**, because a converter loads its model
   stack once per process and writes nothing until a run finishes. A run is
   therefore both the unit of progress and the unit lost to an interruption.
5. The write loop walks the inputs in order, taking prepared markdown where
   the batch produced it.

**A batch never aborts on one failure.** One unreachable URL among twenty must
not cost the other nineteen, so every identifier produces an outcome and the
caller reports them together. The exceptions are raised before the batch
starts - an argument naming nothing, a converter that is absent - because
those mean the command as typed cannot be carried out at all.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

import httpx

from kennis.engine.cancelling import pause
from kennis.engine.corpus.collection import Collection
from kennis.engine.corpus.conversions import KeptConversions, conversions_root
from kennis.engine.corpus.converters import (
    Converter,
    Device,
    ReusedConversion,
    default_converter,
)
from kennis.engine.corpus.document import read_document, write_document
from kennis.engine.corpus.ids import (
    derive_id,
    mint_id,
    natural_key_for_docs,
    natural_key_for_literature,
)
from kennis.engine.corpus.inputs import ResolvedInputs, resolve_inputs
from kennis.engine.corpus.intake import (
    BINARY_FORMATS,
    Converted,
    convert_local_file,
    convert_url,
    detect_format,
    looks_like_url,
    names_a_file,
    sha256_of,
    title_from_markdown,
)
from kennis.engine.corpus.layout import (
    title_filename,
    title_needs_dot_stripped,
    unique_filename,
)
from kennis.engine.corpus.schema import (
    Bibliography,
    CrawlScope,
    DocsFrontmatter,
    DocsPage,
    LiteratureFrontmatter,
    NoteFrontmatter,
    Owner,
    Source,
    utc_now,
)
from kennis.engine.docs.discover import discover_pages, page_key
from kennis.engine.docs.fetch import (
    FetchedPage,
    Validators,
    convert_page,
    fetch_page,
    fetch_page_if_changed,
)
from kennis.engine.docs.http import USER_AGENT as DOCS_USER_AGENT
from kennis.engine.docs.http import OffSite, get_within, origin_of
from kennis.engine.docs.sites import (
    DocsSite,
    project_name_from_url,
    validate_project_name,
)
from kennis.engine.docs.versions import (
    UNVERSIONED,
    checked_version,
    make_current_if_highest,
    project_versions,
    version_in_address,
)
from kennis.engine.errors import (
    ConversionFailed,
    ConverterRefused,
    GraphicsCardFailed,
    InputError,
    KennisError,
)
from kennis.engine.events import (
    Diagnostic,
    DiscardingSink,
    DocumentSkipped,
    EventSink,
    ItemFinished,
    ItemStarted,
    MetadataUnavailable,
    NoPagesDiscovered,
    OperationFinished,
    Outcome,
    PageIncomplete,
    Progress,
    Severity,
    SymbolsUnnamed,
    TitleDotStripped,
)
from kennis.engine.groups import checked_group, checked_project, group_directory
from kennis.engine.literature.citekeys import (
    derive_citekey,
    literature_stem,
    unique_citekey,
)
from kennis.engine.literature.entry_types import ARXIV_ENTRY_TYPE, checked_entry_type
from kennis.engine.literature.fetch import PaperText, fetch_paper
from kennis.engine.literature.identifiers import (
    BibEntry,
    PaperIdentifier,
    find_paper_identifiers,
    identifier_if_reference,
    local_name_if_given,
    looks_like_bibtex,
    parse_bibtex_file,
)
from kennis.engine.literature.metadata import (
    PaperMetadata,
    UnknownToArxiv,
    lookup_arxiv_metadata,
    lookup_doi_metadata,
)
from kennis.engine.literature.unpaywall import open_copy_of
from kennis.engine.parallel import PARALLEL_REQUESTS, fetched_in_parallel
from kennis.engine.refusals import (
    AmbiguousIdentity,
    BibliographyIncomplete,
    IdentityMismatch,
    NoArxivText,
    NoIdentity,
    NoPublisherText,
    NotAnInput,
    NothingConverted,
    Quoted,
    Refusal,
    SameContent,
    SamePage,
    SamePaper,
    SiteUnreached,
    UnknownPaper,
)
from kennis.engine.settings import own_directories
from kennis.engine.shell import quoted_for_this_shell

# Identifies kennis to a documentation host, so the traffic can be
# attributed and, if a site wishes, blocked.

# How long kennis waits between requests to one host. The two differ because
# the hosts do: arXiv states a three-second interval for its API and answers a
# burst with 406, while a documentation site is being asked for pages it
# serves statically. Both are defaults a caller may override through
# `AddOptions.request_delay_seconds`, because how patient to be with someone
# else's server is a judgement kennis should not make on the user's behalf.
ARXIV_DELAY_SECONDS = 3.0
_DOCS_DELAY_SECONDS = 0.2


@dataclass(frozen=True, slots=True)
class AddOptions:
    """Everything one add invocation can vary."""

    title: str | None = None
    group: str | None = None
    keep_original: bool = False
    # The device to convert on for this add alone, over
    # `conversion.device`: the CPU, for a document that failed on a
    # graphics card another program held (#696). None is the setting.
    device: Device | None = None
    # An arXiv identifier, DOI or bibcode supplied by hand for a paper that
    # does not state one on its own first page. Literature only.
    identifier: str | None = None
    citekey: str | None = None
    # What the paper is, in biblatex's entry types: over a `.bib` entry's
    # type and the DOI registry's, and required with a `local:` identifier,
    # whose paper nothing else describes (#728). Literature only.
    entry_type: str | None = None
    # The reader's email for Unpaywall, which looks up a free, legal copy
    # of a paper known only by its DOI. Empty: it is not asked. Literature
    # only.
    unpaywall_email: str = ""
    # The docs project a page belongs to: a frontmatter field and a directory
    # name both. Derived from the site's host when it is not given, which a
    # local file has none of. Docs only.
    project: str | None = None
    # Which version of the project's documentation the pages are, filed as
    # `docs/<project>/<version>/`. Read from the address when not given; a
    # local file joins the project's current version (#489). Docs only.
    version: str | None = None
    # How a docs site's pages are found, and how far the walk reaches.
    # `discovery` left out is probed for; the answer is recorded per page.
    discovery: str | None = None
    path_prefix: str | None = None
    exclude: tuple[str, ...] = ()
    max_pages: int = 300
    max_depth: int = 5
    # Ask the site again for each page already held, and rewrite one that
    # changed where it is. Without it a held page is not asked for. Docs
    # only (#489).
    refresh: bool = False
    # Seconds between requests to one host. None takes the default for the
    # collection being added to, which differs because the hosts do. Zero is
    # how a caller whose transport never leaves the machine says so.
    request_delay_seconds: float | None = None
    # Extra suffixes a directory walk accepts, beyond the ones kennis knows.
    extra_file_types: tuple[str, ...] = ()
    # How many documents one converter run takes. Zero means one run for the
    # whole batch, which converts fastest and reports nothing until the end.
    batch_size: int = 8
    # Who owns what this add writes. `user` for every add a person makes;
    # `pack:<id>` only for `corpus sync`, which is materialising what a
    # pack declared. It is here rather than a parameter on each writer
    # because `AddOptions` is the channel every adder already takes.
    owner: Owner = "user"
    # The digest of the declaration this document is being written for,
    # recorded so the next sync can tell a changed declaration from an
    # unchanged one without refetching. Set only by `corpus sync`.
    pack_sha256: str | None = None
    # The declaring pack's folder in the store, when that pack ships the
    # file being added (Brian, 2026-10-26). The one place inside kennis's
    # own files an add may read from. Set only by `corpus sync`.
    pack_store: Path | None = None
    # The title, authors and year the declaring pack gives the paper. Each
    # fills only what arXiv or the DOI's registry did not answer, as
    # `_rewrote_bibliography` does for a paper already held: a paper
    # written while neither answered was filed with no authors and no
    # year, and a sync keeps it so. Set only by `corpus sync`.
    declared: PaperMetadata | None = None

    def __post_init__(self) -> None:
        # Both name a directory beneath the collection. Here as well as at
        # the join, so a refusal comes before a download or a conversion.
        # Stored tidied, so `a / b` and `a/b` are one folder everywhere
        # the options travel - the preview, the add and its report.
        object.__setattr__(self, "group", checked_group(self.group))
        object.__setattr__(self, "project", checked_project(self.project))
        if self.version is not None:
            checked_version(self.version)
        if self.entry_type is not None:
            object.__setattr__(self, "entry_type", checked_entry_type(self.entry_type))


@dataclass(frozen=True, slots=True)
class AddOutcome:
    """What became of one identifier.

    `outcome` is the event stream's own vocabulary rather than a second enum:
    a duplicate is `UNCHANGED`, because the corpus already holds the document
    and nothing was written - the `=` marker that carries no colour, since it
    is the absence of news.
    """

    identifier: str
    outcome: Outcome
    document_id: str | None = None
    title: str | None = None
    path: Path | None = None
    # Why, as data. A sentence built here could not be restyled, offered
    # as a button, or turned into a form with the missing field already
    # filled; `render/refusals.py` has the words. Concern #321.
    refusal: Refusal | None = None
    # The kept conversion an added document was written from, when it was
    # not converted in this add.
    reused: ReusedConversion | None = None


@dataclass(frozen=True, slots=True)
class AddReport:
    """What one add invocation did, per item and in total."""

    outcomes: list[AddOutcome]
    elapsed_seconds: float
    # What the hosted converter charged for this invocation, in cents.
    # `None` when nothing reported a cost, which is every local conversion.
    cost_cents: float | None = None
    # Ligature repairs made while converting. Zero is the ordinary case.
    repairs: int = 0
    # Maths symbols named from the PDF's fonts while converting (#776).
    symbols_restored: int = 0
    # Letter-spaced headings rejoined while converting (#776).
    headings_rejoined: int = 0

    @property
    def counts(self) -> dict[Outcome, int]:
        tally: dict[Outcome, int] = {}
        for outcome in self.outcomes:
            tally[outcome.outcome] = tally.get(outcome.outcome, 0) + 1
        return tally


@dataclass
class Uniqueness:
    """The bookkeeping a batch keeps consistent as it goes.

    Loaded once per batch. Every write updates it in place, so the second
    document in a batch sees the first - which is what makes two files of
    identical content in one command produce one document rather than two.
    """

    identifiers: set[str] = field(default_factory=set)
    filenames: set[str] = field(default_factory=set)
    checksums: dict[str, str] = field(default_factory=dict)
    # Document identifier to title, so a duplicate can be reported by the
    # same name the original was added under. Without it one report names an
    # added document by its title and an unchanged one by the argument that
    # reached it, which reads as two different things happening.
    titles: dict[str, str] = field(default_factory=dict)
    # Citekeys in use, so a derived one can be disambiguated against them.
    citekeys: set[str] = field(default_factory=set)
    # A lower-cased arXiv identifier, DOI or bibcode to the document holding
    # it. The only thing that catches the same paper reached by two routes: a
    # `.bib` entry and a bare arXiv identifier derive different citekeys and
    # share no source bytes, so neither the citekey nor the checksum can.
    identities: dict[str, str] = field(default_factory=dict)
    # Document identifier to its file, so a refresh can read the copy held.
    paths: dict[str, Path] = field(default_factory=dict)

    # Documents the survey could not validate, one line each. Reported as
    # diagnostics rather than dropped: a corpus served nine tenths of in
    # silence is worse than one that says what is wrong.
    problems: list[str] = field(default_factory=list)

    @classmethod
    def of(cls, collection: Collection) -> Uniqueness:
        """Built from the survey rather than from validated documents.

        A document kennis cannot validate still holds an identifier and a
        checksum that are plain YAML keys, and both have to stay reserved:
        skipping it would let `mint_id` reissue its identifier, and would make
        a re-add of its source write a second copy instead of reporting a
        duplicate. Its filename is reserved even when its YAML will not parse
        at all and there is nothing else to read.
        """
        record = cls()
        for facts in collection.survey():
            record.filenames.add(facts.reserved_filename)
            if facts.citekey:
                record.citekeys.add(facts.citekey)
            if facts.identifier:
                record.identifiers.add(facts.identifier)
                record.paths[facts.identifier] = facts.md_path
                if facts.title:
                    record.titles[facts.identifier] = facts.title
                if facts.checksum:
                    record.checksums[facts.checksum] = facts.identifier
                for identity in facts.identities:
                    record.identities[identity] = facts.identifier
            if facts.problem:
                record.problems.append(facts.problem)
        return record


@dataclass
class _Plan:
    """Everything settled about a batch's binary documents before writing."""

    # Ready to write, keyed by the path as the caller spelled it.
    converted: dict[Path, Converted] = field(default_factory=dict)
    # Already answered: a duplicate found by checksum, or a document the
    # converter could not convert.
    settled: dict[Path, AddOutcome] = field(default_factory=dict)
    # Page-one text per document, page furniture included. Unused by notes;
    # literature is what reads it.
    front_page: dict[Path, str] = field(default_factory=dict)
    # Page one's header, footer, margin and page number: where a paper
    # stamps its own identity (#689).
    stamps: dict[Path, str] = field(default_factory=dict)
    # What the conversions cost in cents, summed across the runs, when the
    # converter reported anything. `None` means no run reported a cost -
    # which is every local conversion. Concern #146.
    cost_cents: float | None = None
    # Ligature repairs made across the batch. Concern #151.
    repairs: int = 0
    # Maths symbols restored across the batch (#776).
    symbols_restored: int = 0
    # Letter-spaced headings rejoined across the batch (#776).
    headings_rejoined: int = 0
    # The documents answered from a kept conversion, keyed as `converted`.
    reused: dict[Path, ReusedConversion] = field(default_factory=dict)

    def reused_by(self, outcome: AddOutcome, path: Path | None) -> AddOutcome:
        """`outcome`, saying which kept conversion it was written from when
        it is an added document that was not converted now."""
        reused = None if path is None else self.reused.get(path)
        if reused is None or outcome.outcome is not Outcome.ADDED:
            return outcome
        return replace(outcome, reused=reused)


def _delay_for(options: AddOptions, default: float) -> float:
    """Seconds between requests to one host, for this invocation.

    The caller's own figure when it gave one, including zero, and the
    collection's default otherwise. Zero and None have to mean different
    things here: zero is a caller saying it contacts nothing, None is a
    caller with no opinion.
    """
    if options.request_delay_seconds is None:
        return default
    return max(0.0, options.request_delay_seconds)


def add_notes(
    collection: Collection,
    identifiers: Sequence[str],
    options: AddOptions | None = None,
    *,
    converter: Converter | None = None,
    events: EventSink | None = None,
    client: httpx.Client | None = None,
) -> AddReport:
    """Add local files or URLs to the notes collection.

    Notes extend the base schema with nothing: no natural key, no namespaced
    block. They are addressed by their surrogate identifier and reconciled
    against nothing.
    """
    options = options or AddOptions()
    sink: EventSink = events or DiscardingSink()
    started_at = time.monotonic()

    resolved = resolve_inputs(
        identifiers,
        extra_file_types=options.extra_file_types,
        kept_out=own_directories(collection.root),
        admitted=_admitted(options),
    )
    record = Uniqueness.of(collection)
    _report_problems(record, sink)
    outcomes: list[AddOutcome] = reported_skips(resolved, sink)
    plan = _plan_binaries(
        _binary_candidates(item.identifier for item in resolved.items),
        record,
        options,
        KeptConversions(
            converter or default_converter(options.device),
            conversions_root(collection.root),
        ),
        sink,
        collection.name,
    )

    # How far the add is, as a conversion says it: none before the first
    # item, and one after each. A folder of 2594 notes named one path after
    # another and never how many were left (#11).
    sink.emit(Progress(operation="add", completed=0, total=len(resolved.items)))
    for number, item in enumerate(resolved.items, start=1):
        sink.emit(ItemStarted(operation="add", item=item.identifier))
        outcome = _add_one(
            collection,
            item.identifier,
            item.group,
            record,
            options,
            plan,
            sink,
            client,
        )
        outcome = plan.reused_by(outcome, Path(item.identifier).expanduser())
        outcomes.append(outcome)
        sink.emit(
            ItemFinished(
                operation="add",
                item=item.identifier,
                outcome=outcome.outcome,
                refusal=outcome.refusal,
            )
        )
        sink.emit(
            Progress(operation="add", completed=number, total=len(resolved.items))
        )

    report = AddReport(
        outcomes=outcomes,
        elapsed_seconds=time.monotonic() - started_at,
        cost_cents=plan.cost_cents,
        repairs=plan.repairs,
        symbols_restored=plan.symbols_restored,
        headings_rejoined=plan.headings_rejoined,
    )
    sink.emit(
        OperationFinished(
            operation="add",
            elapsed_seconds=report.elapsed_seconds,
            counts=report.counts,
        )
    )
    return report


def _add_one(
    collection: Collection,
    identifier: str,
    walked_group: str,
    record: Uniqueness,
    options: AddOptions,
    plan: _Plan,
    sink: EventSink,
    client: httpx.Client | None = None,
) -> AddOutcome:
    """One identifier, from settled-or-converted to written-or-refused."""
    settled = plan.settled.get(Path(identifier).expanduser())
    if settled is not None:
        return replace(settled, identifier=identifier)

    try:
        converted = _convert(identifier, options, plan, client)
    except KennisError as error:
        return AddOutcome(
            identifier=identifier, outcome=Outcome.FAILED, refusal=Quoted(str(error))
        )

    existing = duplicate_of(record, converted)
    if existing is not None:
        return AddOutcome(
            identifier=identifier,
            outcome=Outcome.UNCHANGED,
            document_id=existing,
            title=record.titles.get(existing),
            refusal=SameContent(document_id=existing),
        )
    if converted.doubts:
        sink.emit(
            Diagnostic(
                severity=Severity.WARNING,
                detail=PageIncomplete(url=identifier, doubts=converted.doubts),
            )
        )

    # The name the file had comes before the heading inside it. A note is
    # something a person wrote and named, and the name they typed is the one
    # they will look for; the heading is a fallback for a source that has no
    # filename at all - a URL, or text typed at the command line. Literature
    # keeps the other order, because there `identity.title` leads and the
    # heading is the right second choice for a paper. Concern #189.
    title = (
        options.title
        or converted.source_name
        or converted.suggested_title
        or identifier
    )
    if title_needs_dot_stripped(title):
        sink.emit(
            Diagnostic(
                severity=Severity.WARNING,
                detail=TitleDotStripped(title=title),
            )
        )

    document_id, path = write_note(
        collection,
        record,
        converted=converted,
        title=title,
        group=_group_for(options, walked_group),
    )
    return AddOutcome(
        identifier=identifier,
        outcome=Outcome.ADDED,
        document_id=document_id,
        title=title,
        path=path,
    )


def write_note(
    collection: Collection,
    record: Uniqueness,
    *,
    converted: Converted,
    title: str,
    group: str | None,
    owner: Owner = "user",
    pack_sha256: str | None = None,
) -> tuple[str, Path]:
    """Write one converted source as a note, keeping `record` current.

    Shared with `engine/remember.py`, which has a `Converted` it built from
    prose rather than from a file. Both paths must mint identifiers and
    reserve filenames against the same view of the collection, so there is
    one writer rather than two.
    """
    document_id = mint_id(record.identifiers)
    record.identifiers.add(document_id)

    filename = unique_filename(title_filename(title), record.filenames)
    record.filenames.add(filename)

    frontmatter = NoteFrontmatter(
        id=document_id,
        title=title,
        owner=owner,
        source=Source(
            origin=converted.origin,
            via=converted.via,
            format=converted.format,
            sha256=converted.sha256,
            original=converted.original_name,
            pack_sha256=pack_sha256,
            quality=converted.quality,
            reader=converted.reader,
            reader_version=converted.reader_version,
        ),
    )

    target_dir = group_directory(collection.path, group)
    document = write_document(
        target_dir / filename,
        frontmatter=frontmatter,
        body=converted.markdown,
        assets=_assets_of(converted),
    )
    if converted.sha256:
        record.checksums[converted.sha256] = document_id
    return document_id, document.md_path


def _group_for(options: AddOptions, walked: str) -> str | None:
    """Where one walked file lands, given the option and its own subdirectory.

    `group` is a *prefix* rather than an override once a directory is being
    walked: collapsing every file into one flat group would undo the thing the
    mirrored structure is for, which is keeping same-named files - a
    `README.md` per subdirectory - apart.
    """
    if not walked:
        return options.group
    return f"{options.group}/{walked}" if options.group else walked


def _report_problems(record: Uniqueness, sink: EventSink) -> None:
    """Say what the collection holds that kennis could not read.

    Reported rather than dropped, and reported without stopping: a corpus
    served nine tenths of in silence is worse than one that says what is
    wrong, but being told must not cost the operation.
    """
    for problem in record.problems:
        sink.emit(
            Diagnostic(
                severity=Severity.WARNING,
                detail=DocumentSkipped(problem=problem),
                resolution="kennis corpus status",
            )
        )


def reported_skips(resolved: ResolvedInputs, sink: EventSink) -> list[AddOutcome]:
    """Files the walk declined, reported rather than dropped in silence."""
    outcomes: list[AddOutcome] = []
    for skip in resolved.skipped:
        outcomes.append(
            AddOutcome(
                identifier=skip.identifier,
                outcome=Outcome.SKIPPED,
                refusal=skip.refusal,
            )
        )
        sink.emit(
            ItemFinished(
                operation="add",
                item=skip.identifier,
                outcome=Outcome.SKIPPED,
                refusal=skip.refusal,
            )
        )
    return outcomes


def _convert(
    identifier: str,
    options: AddOptions,
    plan: _Plan,
    client: httpx.Client | None = None,
) -> Converted:
    """A local path or an http(s) URL becomes markdown."""
    if looks_like_url(identifier):
        return convert_url(
            identifier, keep_original=options.keep_original, client=client
        )

    path = Path(identifier).expanduser()
    if path.is_file():
        ready = plan.converted.get(path)
        if ready is not None:
            return ready
        return convert_local_file(path, keep_original=options.keep_original)

    # The outcome names the identifier, so the reason does not: one that
    # did made every missing file a reason of its own (#473).
    raise _Unresolved(
        "not an existing file or an http(s) URL, and no resolver recognised it"
    )


class _Unresolved(KennisError):
    """An identifier notes cannot make sense of.

    Collected as a failed outcome rather than raised out of the batch: another
    collection's resolver might have recognised it, and the rest of this batch
    is still worth adding.
    """

    default_resolution = "kennis corpus add --help"


def _assets_of(converted: Converted) -> dict[str, bytes] | None:
    """What is written beside a document's markdown: the images it links,
    and its original when that was kept. None when there is neither, which
    is what keeps the document a single file.

    The two cannot share a name. An image is sixteen hexadecimal characters
    and a raster suffix (`images.kept_images`), and only a converter
    produces one, whose original is a `.pdf`, `.docx`, `.pptx` or `.xlsx`.
    """
    assets = dict(converted.images)
    if converted.original_bytes is not None and converted.original_name is not None:
        assets[converted.original_name] = converted.original_bytes
    return assets or None


def duplicate_of(record: Uniqueness, converted: Converted) -> str | None:
    if converted.sha256 is None:
        return None
    return record.checksums.get(converted.sha256)


def _not_converted(
    path: Path,
    problem: str | None,
    on_graphics_card: bool,
    collection: str,
    options: AddOptions,
) -> NothingConverted:
    """A document the converter produced nothing from, with what the same
    add on the CPU would need when the graphics card was the fault."""
    return NothingConverted(
        name=path.name,
        problem=problem,
        path=str(path),
        collection=collection,
        group=options.group or "",
        on_graphics_card=on_graphics_card,
    )


def _plan_binaries(
    candidates: Sequence[Path],
    record: Uniqueness,
    options: AddOptions,
    converter: Converter,
    sink: EventSink,
    collection: str,
) -> _Plan:
    """Settle the duplicates and convert the rest, before anything is written."""
    plan = _Plan()
    pending: list[Path] = []
    for path in candidates:
        existing = record.checksums.get(sha256_of(path.read_bytes()))
        if existing is None:
            pending.append(path)
            continue
        plan.settled[path] = AddOutcome(
            identifier=str(path),
            outcome=Outcome.UNCHANGED,
            document_id=existing,
            title=record.titles.get(existing),
            refusal=SameContent(document_id=existing),
        )
    if not pending:
        return plan

    runs = list(_conversion_runs(pending, options.batch_size))
    # Zero before anything has been converted, then one emission per run that
    # has **finished**. Emitting at the top of the body instead showed a full
    # bar for a single PDF and then sat there for the twenty seconds mineru
    # takes, which reads as a hang rather than as progress. Concern #191.
    sink.emit(Progress(operation="add", completed=0, total=len(runs)))
    for number, run in enumerate(runs, start=1):
        # A run that fails as a whole - a timeout, a crash with no output -
        # fails its own documents and no others. Raised on, it took every
        # run already converted with it, and a 50-PDF add with one bad file
        # in its last run landed nothing after minutes of conversion.
        #
        # Named before it converts: the loop that names each item comes
        # after every conversion, so a sync's bar named the previous paper
        # for the two hours a textbook took (#761). A run of several is
        # named by its first.
        sink.emit(ItemStarted(operation="add", item=str(run[0])))
        try:
            batch = converter.convert(run)
        except ConverterRefused:
            raise
        except ConversionFailed as error:
            for path in run:
                plan.settled[path] = AddOutcome(
                    identifier=str(path),
                    outcome=Outcome.FAILED,
                    refusal=_not_converted(
                        path,
                        str(error),
                        isinstance(error, GraphicsCardFailed),
                        collection,
                        options,
                    ),
                )
            sink.emit(Progress(operation="add", completed=number, total=len(runs)))
            continue
        for path in run:
            markdown = batch.markdown.get(path)
            if markdown is None:
                plan.settled[path] = AddOutcome(
                    identifier=str(path),
                    outcome=Outcome.FAILED,
                    refusal=_not_converted(
                        path,
                        batch.failure_reason,
                        batch.graphics_fault,
                        collection,
                        options,
                    ),
                )
                continue
            plan.converted[path] = convert_local_file(
                path,
                converter=converter,
                keep_original=options.keep_original,
                prepared_markdown=markdown,
                prepared_images=batch.images.get(path),
            )
            plan.front_page[path] = batch.front_page.get(path, "")
            unnamed = batch.symbols_unnamed.get(path, 0)
            if unnamed:
                sink.emit(
                    Diagnostic(
                        severity=Severity.WARNING,
                        detail=SymbolsUnnamed(path=str(path), count=unnamed),
                    )
                )
            plan.stamps[path] = batch.stamps.get(path, "")
            kept_at = batch.kept_at.get(path)
            if kept_at is not None:
                plan.reused[path] = ReusedConversion(
                    converter=converter.name,
                    variant=converter.variant,
                    kept_at=kept_at,
                )
        if batch.cost_cents is not None:
            plan.cost_cents = (plan.cost_cents or 0.0) + batch.cost_cents
        plan.repairs += sum(batch.repairs.values())
        plan.symbols_restored += sum(batch.symbols_restored.values())
        plan.headings_rejoined += sum(batch.headings_rejoined.values())
        sink.emit(Progress(operation="add", completed=number, total=len(runs)))
    return plan


def _binary_candidates(identifiers: Iterable[str]) -> list[Path]:
    """The local files in a batch the converter will have to see.

    Deduplicated: the same PDF named twice in one command would otherwise be
    converted twice, to have the second copy rejected as a duplicate of the
    first.
    """
    candidates: dict[Path, None] = {}
    for identifier in identifiers:
        path = Path(identifier).expanduser()
        if path.is_file() and detect_format(path) in BINARY_FORMATS:
            candidates.setdefault(path, None)
    return list(candidates)


def _conversion_runs(paths: Sequence[Path], size: int) -> Iterator[Sequence[Path]]:
    """Split a conversion into runs of `size`, or one run when `size` is zero.

    A converter writes nothing until a run finishes, so one run over a whole
    folder reports no progress and keeps nothing if it is interrupted.
    Chunking costs one extra model load per run and buys both of those back.
    """
    if size <= 0:
        yield paths
        return
    for start in range(0, len(paths), size):
        yield paths[start : start + size]


# ---------------------------------------------------------------------------
# literature: notes plus bibliographic processing
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Paper:
    """One paper a batch will try to add, before its identity is settled."""

    identifier: str
    group: str = ""
    # A local document to convert, when there is one. A `.bib` entry may name
    # one through its `file =` field.
    path: Path | None = None
    # A document to fetch and convert. The same role `path` plays, reached
    # over the network, so what the server sends decides the conversion
    # exactly as it does for a note. `_Page` below has carried this pair
    # since milestone 2; literature simply never grew it.
    url: str | None = None
    # The entry this came from, when the argument was a `.bib`.
    entry: BibEntry | None = None
    # An identity the argument itself stated, rather than one read off a page.
    stated: PaperIdentifier | None = None


def add_literature(
    collection: Collection,
    identifiers: Sequence[str],
    options: AddOptions | None = None,
    *,
    converter: Converter | None = None,
    events: EventSink | None = None,
    arxiv: httpx.Client | None = None,
    client: httpx.Client | None = None,
) -> AddReport:
    """Add papers to the literature collection.

    Literature is notes plus bibliographic processing: the same ingestion,
    then identifier extraction, arXiv resolution, citekey derivation and a
    `bib` block. It **refuses a document whose identity it cannot establish**,
    because an invented citekey cites nothing and duplicate detection has
    nothing to compare, so the same paper reached by another route lands
    twice.

    `arxiv` is the client the metadata lookups use, so a caller with no
    network - a test, an offline run - supplies one that says so, and sets
    `AddOptions.request_delay_seconds` to zero so the batch is not paced for
    a host it never contacts.
    """
    options = options or AddOptions()
    # An identifier the reader gave that is none is refused, not ignored:
    # ignored, the paper fell back to whatever its front page offered and
    # was stored under an identity nobody gave it.
    local = local_name_if_given(options.identifier) if options.identifier else None
    if local is not None:
        _check_a_local_paper(options)
    elif options.identifier and identifier_if_reference(options.identifier) is None:
        raise InputError(
            f"'{options.identifier}' is not an arXiv identifier, a DOI or an "
            "ADS bibcode, so it cannot say which paper this is",
            resolution="kennis corpus add --help",
        )
    delay = _delay_for(options, ARXIV_DELAY_SECONDS)
    sink: EventSink = events or DiscardingSink()
    started_at = time.monotonic()

    resolved = resolve_inputs(
        identifiers,
        extra_file_types=options.extra_file_types,
        kept_out=own_directories(collection.root),
        admitted=_admitted(options),
    )
    record = Uniqueness.of(collection)
    _report_problems(record, sink)
    outcomes: list[AddOutcome] = reported_skips(resolved, sink)

    papers, refused = _papers_of(resolved)
    outcomes.extend(refused)
    # Emitted here rather than inside `_papers_of`, which stays pure.
    # Without this an argument refused before the loop - a bibliography
    # with no documents, an identifier that names nothing - reached the
    # report and never the log, which inverts the asymmetry the stream
    # exists for: the log records what the report *omits*, not less than
    # it. Found by reading a real run's log. Concern #323.
    for refusal in refused:
        sink.emit(
            ItemFinished(
                operation="add",
                item=refusal.identifier,
                outcome=refusal.outcome,
                refusal=refusal.refusal,
            )
        )
    plan = _plan_binaries(
        # Filtered to the formats that actually need converting, as the notes
        # path does. Passing every local path sent a markdown paper - or one
        # named by a `.bib` `file =` field - to MinerU, which then refused the
        # whole add because it was not installed.
        _binary_candidates(
            str(paper.path) for paper in papers if paper.path is not None
        ),
        record,
        options,
        KeptConversions(
            converter or default_converter(options.device),
            conversions_root(collection.root),
        ),
        sink,
        collection.name,
    )

    # Counted as the notes are (#11).
    sink.emit(Progress(operation="add", completed=0, total=len(papers)))
    for position, paper in enumerate(papers):
        if position and delay:
            pause(delay)
        sink.emit(ItemStarted(operation="add", item=paper.identifier))
        outcome = _add_paper(
            collection, paper, record, options, plan, arxiv, sink, client
        )
        outcome = plan.reused_by(outcome, paper.path)
        outcomes.append(outcome)
        sink.emit(
            ItemFinished(
                operation="add",
                item=paper.identifier,
                outcome=outcome.outcome,
                refusal=outcome.refusal,
            )
        )
        sink.emit(Progress(operation="add", completed=position + 1, total=len(papers)))

    report = AddReport(
        outcomes=outcomes,
        elapsed_seconds=time.monotonic() - started_at,
        cost_cents=plan.cost_cents,
        repairs=plan.repairs,
        symbols_restored=plan.symbols_restored,
        headings_rejoined=plan.headings_rejoined,
    )
    sink.emit(
        OperationFinished(
            operation="add",
            elapsed_seconds=report.elapsed_seconds,
            counts=report.counts,
        )
    )
    return report


def _papers_of(resolved: ResolvedInputs) -> tuple[list[_Paper], list[AddOutcome]]:
    """Classify each resolved input, expanding any `.bib` file into entries.

    The second expansion point in one command - `resolve_inputs` already
    turned a directory into files - and it is here rather than there because
    only literature knows what a `.bib` is.
    """
    papers: list[_Paper] = []
    refused: list[AddOutcome] = []
    for item in resolved.items:
        path = Path(item.identifier).expanduser()

        if looks_like_bibtex(item.identifier) and path.is_file():
            entries = _papers_of_bibtex(path, item.group)
            textless = _entries_without_text(entries)
            if textless:
                # A bibliography is one artifact the user wrote, so it is
                # accepted or refused whole. Writing the half that works
                # leaves them reconciling what landed against what they
                # asked for, and a `file =` field is exactly where the
                # missing documents belong.
                refused.extend(_refuse_bibliography(path, entries, textless))
                continue
            papers.extend(entries)
            continue

        stated = identifier_if_reference(item.identifier)
        if stated is not None:
            papers.append(
                _Paper(identifier=item.identifier, group=item.group, stated=stated)
            )
            continue

        if looks_like_url(item.identifier):
            # A URL is a *document*, exactly as a local file is - not an
            # identity. It still needs `--identifier` or a front page that
            # states one, which is the rule a local PDF already follows, and
            # it is refused for being unidentified rather than for being a
            # URL.
            papers.append(
                _Paper(
                    identifier=item.identifier, group=item.group, url=item.identifier
                )
            )
            continue

        if path.is_file():
            papers.append(
                _Paper(identifier=item.identifier, group=item.group, path=path)
            )
            continue

        refused.append(
            AddOutcome(
                identifier=item.identifier,
                outcome=Outcome.FAILED,
                refusal=NotAnInput(identifier=item.identifier),
            )
        )
    return papers, refused


def _papers_of_bibtex(path: Path, group: str) -> list[_Paper]:
    """One paper per entry, following a `file =` field to a local document."""
    papers: list[_Paper] = []
    for entry in parse_bibtex_file(path):
        document = Path(entry.file_path).expanduser() if entry.file_path else None
        papers.append(
            _Paper(
                identifier=f"{path}:{entry.citekey}",
                group=group,
                path=document if document is not None and document.is_file() else None,
                entry=entry,
                stated=_stated_by(entry),
            )
        )
    return papers


def _entries_without_text(entries: Sequence[_Paper]) -> list[str]:
    """The citekeys of the entries that could not produce a document.

    Decided **statically**, from the bibliography alone: an entry has a body
    if it names a file that exists or carries an arXiv identifier, and both
    are readable without a network. So the whole batch is refused before
    anything is written, rather than discovered part way through.
    """
    return [
        entry.entry.citekey if entry.entry else entry.identifier
        for entry in entries
        if entry.path is None
        and not (entry.stated is not None and entry.stated.kind == "arxiv")
    ]


def _refuse_bibliography(
    path: Path, entries: Sequence[_Paper], textless: Sequence[str]
) -> list[AddOutcome]:
    """One failed outcome per entry, all naming the same cause.

    Every entry that cannot work is named, not the first: naming one would
    have the user fix it and meet the next. The entries that *could* have
    worked are reported too, so the count in the report matches the
    bibliography rather than only its broken part.
    """
    refusal = BibliographyIncomplete(name=path.name, citekeys=tuple(textless))
    return [
        AddOutcome(identifier=entry.identifier, outcome=Outcome.FAILED, refusal=refusal)
        for entry in entries
    ]


def _stated_by(entry: BibEntry) -> PaperIdentifier | None:
    """The identity a `.bib` entry states, by the standing precedence."""
    if entry.arxiv_id:
        return PaperIdentifier(kind="arxiv", value=entry.arxiv_id)
    if entry.doi:
        return PaperIdentifier(kind="doi", value=entry.doi)
    return None


@dataclass(frozen=True, slots=True)
class _Identity:
    """What a paper turned out to be."""

    arxiv_id: str | None = None
    doi: str | None = None
    bibcode: str | None = None
    # The name the reader gave a paper with no published identifier (#727).
    local: str | None = None
    title: str = ""
    authors: str = ""
    year: str = ""
    # biblatex's entry type, from a `.bib` entry or the DOI registry (#728).
    entry_type: str | None = None
    # arXiv's abs page said it has no paper by `arxiv_id` (#723).
    unknown_to_arxiv: bool = False

    @property
    def natural_key(self) -> str | None:
        return natural_key_for_literature(
            arxiv_id=self.arxiv_id,
            doi=self.doi,
            bibcode=self.bibcode,
            local=self.local,
        )

    @property
    def values(self) -> tuple[str, ...]:
        found = (self.arxiv_id, self.doi, self.bibcode)
        published = tuple(value.lower() for value in found if value)
        # Prefixed as `_identities_of` reads it back (#727).
        return published + ((f"local:{self.local}",) if self.local else ())


def _check_a_local_paper(options: AddOptions) -> None:
    """A `local:` identifier names a paper nothing outside describes, so
    its reader gives the title and the entry type (#727, #728); refused
    before anything is converted."""
    # Named as fields, not as one front end's flags: the window shows the
    # same sentence, and the command's help names the flags.
    missing = [
        field
        for field, given in (
            ("a title", options.title),
            ("an entry type", options.entry_type),
        )
        if not given
    ]
    if missing:
        raise InputError(
            f"a local identifier names a paper nothing else describes, so it "
            f"needs {' and '.join(missing)} as well",
            resolution="kennis corpus add --help",
        )


def _add_paper(
    collection: Collection,
    paper: _Paper,
    record: Uniqueness,
    options: AddOptions,
    plan: _Plan,
    arxiv: httpx.Client | None,
    sink: EventSink,
    client: httpx.Client | None = None,
) -> AddOutcome:
    """One paper, from identity to written-or-refused."""
    settled = plan.settled.get(paper.path) if paper.path is not None else None
    if settled is not None:
        return replace(settled, identifier=paper.identifier)

    local = local_name_if_given(options.identifier) if options.identifier else None
    if local is not None:
        return _add_local_paper(
            collection, paper, record, options, plan, arxiv, client, local
        )
    stated = (
        identifier_if_reference(options.identifier)
        if options.identifier
        else paper.stated
    )
    front_page = plan.front_page.get(paper.path, "") if paper.path is not None else ""
    stamps = plan.stamps.get(paper.path, "") if paper.path is not None else ""
    chosen, ambiguous = _choose_identity(stated, stamps, front_page)
    if chosen is None:
        return AddOutcome(
            identifier=paper.identifier,
            outcome=Outcome.FAILED,
            refusal=_unidentified(paper, ambiguous),
        )

    identity = _enrich(chosen, paper.entry, arxiv)
    if identity.unknown_to_arxiv and identity.arxiv_id is not None:
        # Refused before its text is asked for: a paper arXiv has no record
        # of has no rendering either, and was reported as two failures,
        # "did not answer" and "no rendering", neither saying it does not
        # exist (trial 12.6).
        return AddOutcome(
            identifier=paper.identifier,
            outcome=Outcome.FAILED,
            refusal=UnknownPaper(named=paper.identifier, arxiv_id=identity.arxiv_id),
        )
    if chosen.kind == "arxiv" and not identity.authors:
        # A lookup that failed degrades to None by design - refusing to store
        # a paper because arXiv was briefly unreachable trades a small loss
        # for a total one - but it must not do so in silence. What is lost is
        # the author-and-year citekey, and the document is permanent: adding
        # it again reports a duplicate by identity and never retries.
        sink.emit(
            Diagnostic(
                severity=Severity.WARNING,
                detail=MetadataUnavailable(identifier=paper.identifier),
            )
        )
    existing = _duplicate_identity(record, identity)
    if existing is not None:
        return AddOutcome(
            identifier=paper.identifier,
            outcome=Outcome.UNCHANGED,
            document_id=existing,
            title=record.titles.get(existing),
            refusal=SamePaper(document_id=existing),
        )

    converted, _ = _converted_for(paper, identity, options, plan, arxiv, client)
    if isinstance(converted, AddOutcome):
        return converted
    if chosen.kind == "doi" and not (
        identity.title and identity.authors and identity.year
    ):
        # Asked only once there is text to store: a DOI with none is refused
        # whatever its registry says, and the request would be for nothing.
        identity = _described_by_registry(identity, arxiv)
        if not identity.authors:
            sink.emit(
                Diagnostic(
                    severity=Severity.WARNING,
                    detail=MetadataUnavailable(identifier=paper.identifier),
                )
            )

    by_checksum = duplicate_of(record, converted)
    if by_checksum is not None:
        return AddOutcome(
            identifier=paper.identifier,
            outcome=Outcome.UNCHANGED,
            document_id=by_checksum,
            title=record.titles.get(by_checksum),
            refusal=SameContent(document_id=by_checksum),
        )

    identity = _with_declared_gaps(identity, options.declared)
    identity = replace(
        identity,
        entry_type=options.entry_type
        or identity.entry_type
        or (ARXIV_ENTRY_TYPE if identity.arxiv_id else None),
    )
    title = (
        options.title or identity.title or converted.suggested_title or paper.identifier
    )
    citekey = _citekey_for(paper, identity, title, record, options)
    document_id, path = _write_paper(
        collection,
        record,
        converted=converted,
        title=title,
        citekey=citekey,
        identity=identity,
        group=_group_for(options, paper.group),
        owner=options.owner,
        pack_sha256=options.pack_sha256,
    )
    return AddOutcome(
        identifier=paper.identifier,
        outcome=Outcome.ADDED,
        document_id=document_id,
        title=title,
        path=path,
    )


def _add_local_paper(
    collection: Collection,
    paper: _Paper,
    record: Uniqueness,
    options: AddOptions,
    plan: _Plan,
    arxiv: httpx.Client | None,
    client: httpx.Client | None,
    local: str,
) -> AddOutcome:
    """A paper named `local:<name>` by its reader (#727): nothing is looked
    up, its title and entry type are the reader's, and a second add under
    the same name is the same paper, whatever its text."""
    assert options.title is not None
    identity = _Identity(
        local=local,
        title=options.title,
        entry_type=options.entry_type,
        authors=paper.entry.authors if paper.entry else "",
        year=paper.entry.year if paper.entry else "",
    )
    existing = _duplicate_identity(record, identity)
    if existing is not None:
        return AddOutcome(
            identifier=paper.identifier,
            outcome=Outcome.UNCHANGED,
            document_id=existing,
            title=record.titles.get(existing),
            refusal=SamePaper(document_id=existing),
        )
    converted, _ = _converted_for(paper, identity, options, plan, arxiv, client)
    if isinstance(converted, AddOutcome):
        return converted
    citekey = _citekey_for(paper, identity, options.title, record, options)
    document_id, path = _write_paper(
        collection,
        record,
        converted=converted,
        title=options.title,
        citekey=citekey,
        identity=identity,
        group=_group_for(options, paper.group),
        owner=options.owner,
        pack_sha256=options.pack_sha256,
    )
    return AddOutcome(
        identifier=paper.identifier,
        outcome=Outcome.ADDED,
        document_id=document_id,
        title=options.title,
        path=path,
    )


def _with_declared_gaps(
    identity: _Identity, declared: PaperMetadata | None
) -> _Identity:
    """The identity, each empty title, authors or year taken from what
    the pack declares; what the fetch found is kept."""
    if declared is None:
        return identity
    return replace(
        identity,
        title=identity.title or declared.title,
        authors=identity.authors or declared.authors,
        year=identity.year or declared.year,
    )


def _choose_identity(
    stated: PaperIdentifier | None, stamps: str, front_page: str
) -> tuple[PaperIdentifier | None, list[PaperIdentifier]]:
    """The one identifier that names this paper, or why there is none.

    An answer from a person - typed as the argument, supplied with
    `--identifier`, or carried by a `.bib` entry - wins outright. Otherwise
    the front page decides, and only when it is unambiguous.

    **Precedence between kinds is not a guess.** One arXiv identifier and one
    DOI resolve to arXiv, because that is the precedence milestone 1 already
    wrote down and recorded in `id_from`. Two candidates *of the same kind* is
    a guess, because one of them is likely something the paper cites and no
    pattern work distinguishes them, so both are handed back for the caller to
    report.

    **Where comes before what kind** (#689). A paper stamps its own identity
    in the page's header, footer, margin and page number, and cites others
    in its footnotes and body: TRON II's header DOI lost to a footnote's
    arXiv link to TRON I. So the stamps are searched first, by the rules
    above, and the whole page only when they hold no identifier at all.
    """
    if stated is not None:
        return stated, []
    candidates = find_paper_identifiers(stamps) or find_paper_identifiers(front_page)
    if not candidates:
        return None, []
    best = candidates[0].kind
    of_kind = [found for found in candidates if found.kind == best]
    if len(of_kind) > 1:
        return None, of_kind
    return of_kind[0], []


def _unidentified(
    paper: _Paper, ambiguous: list[PaperIdentifier]
) -> NoIdentity | AmbiguousIdentity:
    """Which of the two ways a paper can lack a single identity.

    Both carry `named` - the path where there is one, the identifier
    otherwise - because both remedies act on the document itself, and a
    front end offering one should not have to work out what to call it.
    """
    named = str(paper.path or paper.identifier)
    if ambiguous:
        return AmbiguousIdentity(
            named=named,
            kind=ambiguous[0].kind,
            values=tuple(found.value for found in ambiguous),
        )
    return NoIdentity(named=named)


def _enrich(
    chosen: PaperIdentifier, entry: BibEntry | None, arxiv: httpx.Client | None
) -> _Identity:
    """Turn one identifier into everything known about the paper.

    **Nothing is resolved into anything else.** An arXiv identifier is looked
    up for its metadata, because a citekey needs authors and a year; a DOI
    is described by its registry later, once the paper's text is in hand
    (`_described_by_registry`), and a bibcode is recorded as given. What the
    user named is what the document will be.

    All the identifiers a paper carries are still recorded, because identity
    is what duplicate detection runs on: a `.bib` entry naming both a DOI and
    an eprint reaches the same document by either.
    """
    if chosen.kind == "bibcode":
        return _Identity(
            bibcode=chosen.value,
            title=entry.title if entry else "",
            authors=entry.authors if entry else "",
            year=entry.year if entry else "",
            entry_type=entry.entry_type if entry else None,
        )

    doi = chosen.value if chosen.kind == "doi" else (entry.doi if entry else None)
    arxiv_id = chosen.value if chosen.kind == "arxiv" else None
    # **A DOI is not looked up on arXiv.** It used to be, and arXiv's `doi`
    # field holds the *journal* DOI authors report - so a published paper was
    # silently answered with its preprint, and the stored document differed
    # from the thing asked for. Bringing it back as a stated choice is
    # `future.md` (1).

    title = entry.title if entry else ""
    authors = entry.authors if entry else ""
    year = entry.year if entry else ""
    unknown = False
    if arxiv_id is not None and not (title and authors and year):
        metadata = lookup_arxiv_metadata(arxiv_id, client=arxiv)
        if isinstance(metadata, PaperMetadata):
            title = title or metadata.title
            authors = authors or metadata.authors
            year = year or metadata.year
        unknown = isinstance(metadata, UnknownToArxiv)

    return _Identity(
        arxiv_id=arxiv_id,
        doi=doi,
        title=title,
        authors=authors,
        year=year,
        entry_type=entry.entry_type if entry else None,
        unknown_to_arxiv=unknown,
    )


def _duplicate_identity(record: Uniqueness, identity: _Identity) -> str | None:
    """The document already holding any of this paper's identifiers."""
    for value in identity.values:
        existing = record.identities.get(value)
        if existing is not None:
            return existing
    return None


def _described_by_registry(
    identity: _Identity, client: httpx.Client | None
) -> _Identity:
    """`identity` with what its DOI's registry says filling what it lacks
    (Brian, 2026-10-26), as `_enrich` fills an arXiv paper's from arXiv.
    What a `.bib` entry gave is kept; a registry that cannot answer leaves
    the identity as it was."""
    assert identity.doi is not None
    metadata = lookup_doi_metadata(identity.doi, client=client)
    if metadata is None:
        return identity
    return replace(
        identity,
        title=identity.title or metadata.title,
        authors=identity.authors or metadata.authors,
        year=identity.year or metadata.year,
        entry_type=identity.entry_type or metadata.entry_type,
    )


def _converted_for(
    paper: _Paper,
    identity: _Identity,
    options: AddOptions,
    plan: _Plan,
    arxiv: httpx.Client | None,
    client: httpx.Client | None = None,
) -> tuple[Converted | AddOutcome, str | None]:
    """The markdown for one paper, or why there will not be any.

    **A literature document is a paper's text or it is not written.** There
    are exactly two sources: a local document, converted; and an arXiv
    identifier, fetched from arXiv's LaTeXML rendering. A DOI or a bibcode
    alone is neither, because the publisher's own copy needs a browser
    session kennis does not have.

    This used to write a stub carrying the bibliography. A stub is *indexed*
    like any other document, so it competed in search results with real
    papers and could outrank one on a title match - and a corpus that answers
    a search with a stub is worse than one that answers with nothing, because
    the reader believes they have the paper.
    """
    if paper.url is not None:
        # The same call a note makes, so a URL answering with a PDF is
        # converted and one answering with HTML is converted as HTML - one
        # rule for both collections.
        try:
            return (
                _as_stated(
                    paper.url,
                    identity,
                    convert_url(
                        paper.url, keep_original=options.keep_original, client=client
                    ),
                ),
                None,
            )
        except KennisError as error:
            return (
                AddOutcome(
                    identifier=paper.identifier,
                    outcome=Outcome.FAILED,
                    refusal=Quoted(str(error)),
                ),
                None,
            )

    if (
        paper.path is None
        and identity.arxiv_id is None
        and identity.doi
        and options.unpaywall_email
    ):
        # No arXiv paper to read, so the published copy Unpaywall knows of,
        # when the reader has asked for it to be looked up.
        return _open_copy(paper, identity, options, client), None
    if paper.path is None:
        fetched = (
            fetch_paper(identity.arxiv_id, client=arxiv) if identity.arxiv_id else None
        )
        if fetched is not None and fetched.markdown:
            return (
                Converted(
                    markdown=fetched.markdown,
                    via="html",
                    format="html",
                    origin=_origin_of(identity, paper),
                    sha256=None,
                    # The paper's own heading, which its LaTeXML rendering
                    # always carries. This was the one `Converted` in the
                    # codebase built without it, and the omission only shows
                    # when arXiv's metadata query fails: the title chain then
                    # falls past this step to the identifier, and a document
                    # is stored called `arXiv:2101.11270` with the real title
                    # sitting in its first line. Concern #177.
                    suggested_title=title_from_markdown(fetched.markdown, ""),
                ),
                None,
            )
        return (
            AddOutcome(
                identifier=paper.identifier,
                outcome=Outcome.FAILED,
                refusal=_textless(paper, identity, fetched, options),
            ),
            None,
        )
    prepared = plan.converted.get(paper.path)
    if prepared is not None:
        # As it was prepared, whole. Built again from its markdown alone,
        # which is what this did, it lost the images that markdown links.
        return prepared, None
    try:
        return (
            convert_local_file(paper.path, keep_original=options.keep_original),
            None,
        )
    except KennisError as error:
        return (
            AddOutcome(
                identifier=paper.identifier,
                outcome=Outcome.FAILED,
                refusal=Quoted(str(error)),
            ),
            None,
        )


# How much of a fetched document is its first page, near enough: its own
# identifiers are printed there, and the ones it cites come later.
_FRONT_PAGE_CHARACTERS = 5000


def _as_stated(
    address: str, identity: _Identity, converted: Converted
) -> Converted | AddOutcome:
    """`converted`, unless its first page names a different paper.

    The reader's identifier is taken as fact, and a page that names none
    is taken to be what they said. Only a page naming identifiers of the
    same kind, none of them theirs, is in doubt - and then kennis asks,
    with what it found, rather than filing the document under either.
    """
    kind, stated = _stated_of(identity)
    if stated is None:
        return converted
    found: list[str] = []
    for candidate in find_paper_identifiers(
        converted.markdown[:_FRONT_PAGE_CHARACTERS]
    ):
        if candidate.kind == kind and candidate.value not in found:
            found.append(candidate.value)
    if not found or any(_same(kind, value, stated) for value in found):
        return converted
    return AddOutcome(
        identifier=address,
        outcome=Outcome.FAILED,
        refusal=IdentityMismatch(
            named=address, kind=kind, stated=stated, found=tuple(found)
        ),
    )


def _stated_of(identity: _Identity) -> tuple[str, str | None]:
    if identity.arxiv_id:
        return "arxiv", identity.arxiv_id
    if identity.doi:
        return "doi", identity.doi
    return "bibcode", identity.bibcode


def _same(kind: str, found: str, stated: str) -> bool:
    """One paper, allowing for case and an arXiv version suffix."""
    if kind == "arxiv":
        return _unversioned(found) == _unversioned(stated)
    return found.lower() == stated.lower()


def _unversioned(arxiv_id: str) -> str:
    """`2409.19750v2` as `2409.19750`; `solv-int/9901001` is left whole."""
    return re.sub(r"v\d+$", "", arxiv_id.lower())


def _open_copy(
    paper: _Paper,
    identity: _Identity,
    options: AddOptions,
    client: httpx.Client | None,
) -> Converted | AddOutcome:
    """The published paper from the open copy Unpaywall knows of, or the
    refusal saying there is none - offering an accepted manuscript where
    one exists, for the reader to choose, rather than taking it."""
    assert identity.doi is not None
    copies = open_copy_of(identity.doi, email=options.unpaywall_email, client=client)
    if copies.published is None:
        return AddOutcome(
            identifier=paper.identifier,
            outcome=Outcome.FAILED,
            refusal=NoPublisherText(
                kind="doi",
                value=identity.doi,
                asked_unpaywall=True,
                accepted_manuscript=copies.accepted,
                unpaywall_unanswered=copies.unanswered,
            ),
        )
    try:
        return _as_stated(
            copies.published,
            identity,
            convert_url(
                copies.published, keep_original=options.keep_original, client=client
            ),
        )
    except KennisError as error:
        return AddOutcome(
            identifier=paper.identifier,
            outcome=Outcome.FAILED,
            refusal=Quoted(str(error)),
        )


def _textless(
    paper: _Paper,
    identity: _Identity,
    fetched: PaperText | None,
    options: AddOptions,
) -> NoPublisherText | NoArxivText:
    """Why this paper has no body, as one of two distinct refusals.

    Deliberately not `NoIdentity`. That one means kennis does not know
    *what* the paper is and notes is the honest home for it; these two
    mean the paper is identified perfectly well and its text is
    elsewhere. Offering notes here would file a known paper in the wrong
    collection, which is why neither of these carries that remedy.
    """
    if identity.arxiv_id is None:
        return NoPublisherText(
            kind="doi" if identity.doi else "bibcode",
            value=str(identity.doi or identity.bibcode),
        )
    return NoArxivText(
        named=str(paper.path or paper.identifier),
        arxiv_id=identity.arxiv_id,
        declined=fetched.reason if fetched is not None else None,
        unreached=fetched.unreached if fetched is not None else False,
    )


def _origin_of(identity: _Identity, paper: _Paper) -> str:
    if identity.arxiv_id:
        return f"arxiv:{identity.arxiv_id}"
    if identity.doi:
        return f"doi:{identity.doi}"
    if identity.bibcode:
        return f"bibcode:{identity.bibcode}"
    return paper.identifier


def _citekey_for(
    paper: _Paper,
    identity: _Identity,
    title: str,
    record: Uniqueness,
    options: AddOptions,
) -> str:
    """The paper's citekey: its own if it has one, derived otherwise.

    **A `.bib` entry keeps its own.** That key is what the user's own
    bibliography already cites, and deriving a new one would break every
    reference in their writing. Derivation is for a paper that arrived without
    one - a bare arXiv identifier, or a PDF with no bibliography.
    """
    base = (
        options.citekey
        or (paper.entry.citekey if paper.entry else None)
        or derive_citekey(authors=identity.authors, year=identity.year, title=title)
    )
    return unique_citekey(base, record.citekeys)


def _write_paper(
    collection: Collection,
    record: Uniqueness,
    *,
    converted: Converted,
    title: str,
    citekey: str,
    identity: _Identity,
    group: str | None,
    owner: Owner = "user",
    pack_sha256: str | None = None,
) -> tuple[str, Path]:
    """Write one paper, keeping `record` current.

    The surrogate identifier is **derived from the natural key**, not minted:
    two machines that fetch the same paper then write byte-identical files and
    git has nothing to resolve. `id_from` records which key it came from, so
    the derivation is auditable rather than guessable.
    """
    natural_key = identity.natural_key
    document_id = derive_id(natural_key) if natural_key else mint_id(record.identifiers)
    record.identifiers.add(document_id)
    record.citekeys.add(citekey)
    for value in identity.values:
        record.identities[value] = document_id

    # `title - authors - year`, not the title alone: a directory listing of
    # papers is scanned by author and year, and titles repeat across reviews,
    # proceedings and preprint-plus-published pairs. What is unknown is left
    # out, so a paper with no metadata is named exactly as it was before.
    # Concern #190.
    filename = unique_filename(
        title_filename(
            literature_stem(title=title, authors=identity.authors, year=identity.year)
        ),
        record.filenames,
    )
    record.filenames.add(filename)

    frontmatter = LiteratureFrontmatter(
        id=document_id,
        title=title,
        owner=owner,
        id_from=natural_key,
        source=Source(
            origin=converted.origin,
            via=converted.via,
            format=converted.format,
            sha256=converted.sha256,
            original=converted.original_name,
            pack_sha256=pack_sha256,
            quality=converted.quality,
            reader=converted.reader,
            reader_version=converted.reader_version,
        ),
        bib=Bibliography(
            citekey=citekey,
            authors=identity.authors or None,
            year=identity.year or None,
            doi=identity.doi,
            arxiv_id=identity.arxiv_id,
            bibcode=identity.bibcode,
            local=identity.local,
            entry_type=identity.entry_type,
        ),
    )

    target_dir = group_directory(collection.path, group)
    document = write_document(
        target_dir / filename,
        frontmatter=frontmatter,
        body=converted.markdown,
        assets=_assets_of(converted),
    )
    if converted.sha256:
        record.checksums[converted.sha256] = document_id
    return document_id, document.md_path


# ---------------------------------------------------------------------------
# Docs: notes plus site structure
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Page:
    """One page a batch will try to add, before it is fetched."""

    key: str
    project: str
    # The page's URL, for a page discovered on a site.
    url: str | None = None
    # A local file, for a page that was never on the site at all.
    path: Path | None = None
    # HTML the discovery walk already downloaded, so a crawl does not pay for
    # every page twice.
    html: str | None = None
    base_url: str | None = None
    # The folder it is filed in below its project (#489).
    version: str | None = None
    # What the site says its own release is.
    release: str | None = None
    crawl: CrawlScope | None = None
    # A file at an address - a PDF, a markdown or a source file - fetched and
    # converted whole, rather than a page of a site.
    whole_file: bool = False
    # Seconds to wait before fetching it, when its site asked for longer
    # than the batch's own delay.
    pace: float | None = None
    # The site's answer, fetched with the other pages before any is written.
    fetched: _Fetched | None = None

    @property
    def identifier(self) -> str:
        """What this page is called in the event stream and the report."""
        return self.url or (str(self.path) if self.path else self.key)


def _admitted(options: AddOptions) -> tuple[Path, ...]:
    """Where in kennis's own files this add may read: a pack's store
    folder, for a sync adding what the pack ships, and nowhere otherwise."""
    return () if options.pack_store is None else (options.pack_store,)


def add_docs(
    collection: Collection,
    identifiers: Sequence[str],
    options: AddOptions | None = None,
    *,
    events: EventSink | None = None,
    client: httpx.Client | None = None,
) -> AddReport:
    """Add documentation pages to the docs collection.

    Docs is notes plus site-structure processing: the same ingestion, then a
    project to group by and a page key within it. **A page's identity is that
    pair**, so its surrogate identifier is derived rather than minted, and
    adding the same site twice reports every page unchanged instead of
    writing a second copy of the site.

    An argument is either a documentation site, whose pages are discovered and
    fetched, or a local file filed into an existing project - source and
    collection are independent, so a hand-written tutorial belongs in a docs
    project as readily as a crawled page does.

    `client` is supplied by the caller so a test hands over a transport that
    never touches the network; left out, one is built and closed here.
    """
    options = options or AddOptions()
    sink: EventSink = events or DiscardingSink()
    started_at = time.monotonic()

    record = Uniqueness.of(collection)
    _report_problems(record, sink)

    owned = client is None
    active = client or httpx.Client(
        headers={"User-Agent": DOCS_USER_AGENT}, follow_redirects=True
    )
    delay = _delay_for(options, _DOCS_DELAY_SECONDS)
    try:
        pages, outcomes = _pages_of(
            identifiers, options, active, delay, sink, docs_root=collection.path
        )
        done = 0

        def advance(_: object, __: object) -> None:
            nonlocal done
            done += 1
            sink.emit(Progress(operation="add", completed=done, total=len(pages)))

        pages = _fetched_ahead(
            pages, record, active, options, delay=delay, on_fetched=advance
        )
        requested = 0
        for page in pages:
            # A file fetched whole is the one page still asked for here, one
            # at a time, because it may be a PDF for the converter. A page
            # that costs no request - fetched ahead, downloaded by the crawl,
            # a local file, or already held - costs no wait: a re-crawl of a
            # held site once slept before every page it then skipped.
            wait = page.pace if page.pace is not None else delay
            if page.fetched is None and _requests(
                page, record, refresh=options.refresh
            ):
                if requested and wait:
                    pause(wait)
                requested += 1
            sink.emit(ItemStarted(operation="add", item=page.identifier))
            outcome = _add_page(collection, page, record, active, options)
            outcomes.append(outcome)
            sink.emit(
                ItemFinished(
                    operation="add",
                    item=page.identifier,
                    outcome=outcome.outcome,
                    refusal=outcome.refusal,
                )
            )
            # The display sink draws its bar from `Progress` alone, by
            # design: an item's outcome is reported afterwards from the
            # report, where it can be counted and capped. So a loop that
            # emits only item events leaves the bar at zero for as long as it
            # runs - which for twenty pages at the politeness delay is over a
            # minute of a bar that looks stuck. A page fetched ahead was
            # counted when it arrived.
            if page.fetched is None:
                advance(page, None)
    finally:
        if owned:
            active.close()

    report = AddReport(outcomes=outcomes, elapsed_seconds=time.monotonic() - started_at)
    sink.emit(
        OperationFinished(
            operation="add",
            elapsed_seconds=report.elapsed_seconds,
            counts=report.counts,
        )
    )
    return report


def _pages_of(
    identifiers: Sequence[str],
    options: AddOptions,
    client: httpx.Client,
    delay: float,
    sink: EventSink,
    *,
    docs_root: Path,
) -> tuple[list[_Page], list[AddOutcome]]:
    """Expand each argument into the pages it names.

    A site expands into every page it publishes, which is the same shape as a
    `.bib` file expanding into entries: one argument becoming many, after
    input resolution rather than during it, because only docs knows what a
    documentation site is.
    """
    pages: list[_Page] = []
    outcomes: list[AddOutcome] = []

    # Checked whole before any site is crawled: a local page with no project
    # name, after a minute of crawling the site beside it, threw the crawl
    # away.
    unusable = unusable_docs_input(
        identifiers,
        project=options.project,
        version=options.version,
        docs_root=docs_root,
    )
    if unusable is not None:
        raise docs_input_refused(*unusable)

    for identifier in identifiers:
        if looks_like_url(identifier) and names_a_file(identifier):
            # One document, not a site: crawling from a PDF's address walked
            # the site it was on, and a file was never what that found.
            project = (
                validate_project_name(options.project)
                if options.project is not None
                else project_name_from_url(identifier)
            )
            pages.append(
                _Page(
                    key=page_key(identifier, "/"),
                    project=project,
                    url=identifier,
                    base_url=identifier,
                    version=docs_version(
                        identifier,
                        project=project,
                        version=options.version,
                        docs_root=docs_root,
                    ),
                    whole_file=True,
                )
            )
            continue
        if looks_like_url(identifier):
            offered = _pages_of_site(identifier, options, client, delay, sink)
            if isinstance(offered, AddOutcome):
                outcomes.append(offered)
            else:
                pages.extend(offered)
            continue

        path = Path(identifier).expanduser()
        if options.project is None:
            raise docs_input_refused(identifier, "unnamed")
        project = validate_project_name(options.project)
        pages.append(
            _Page(
                key=path.stem,
                project=project,
                path=path,
                version=docs_version(
                    identifier,
                    project=project,
                    version=options.version,
                    docs_root=docs_root,
                ),
            )
        )
    return pages, outcomes


def docs_version(
    identifier: str, *, project: str | None, version: str | None, docs_root: Path
) -> str | None:
    """The version `identifier`'s pages are filed under, or None when there
    is none to take (#489).

    The one named, else the one in a site's address. A site is never filed
    under a version it did not say: a file - local or at an address - may
    join its project's current version instead, because it extends what is
    held rather than describing a release of its own.
    """
    if version is not None:
        return version
    if looks_like_url(identifier):
        found = version_in_address(identifier)
        if found is not None or not names_a_file(identifier):
            return found
    if project is None:
        return None
    held = project_versions(docs_root).get(project)
    return held.current if held is not None else None


type DocsInputProblem = Literal["missing", "unnamed", "unversioned"]


def unusable_docs_input(
    identifiers: Sequence[str],
    *,
    project: str | None,
    version: str | None = None,
    docs_root: Path | None = None,
) -> tuple[str, DocsInputProblem] | None:
    """The first argument a docs add cannot use, and why: a file that does
    not exist, a local page with no project to file it under, or anything
    with no version to file it under (#489).

    Its own function so a front end can ask before the add starts, while
    what was typed is still in front of the person who typed it. Without
    `docs_root` the version is not checked.
    """
    for identifier in identifiers:
        if not looks_like_url(identifier):
            if not Path(identifier).expanduser().is_file():
                return identifier, "missing"
            if project is None:
                return identifier, "unnamed"
        if docs_root is None:
            continue
        owner = project
        if owner is None and looks_like_url(identifier):
            try:
                owner = project_name_from_url(identifier)
            except InputError:
                owner = None
        found = docs_version(
            identifier, project=owner, version=version, docs_root=docs_root
        )
        if found is None:
            return identifier, "unversioned"
    return None


def docs_input_refused(
    identifier: str, reason: DocsInputProblem, *, command: str = "kennis corpus add"
) -> InputError:
    """Why `identifier` cannot be added as documentation. `command` is the
    one typed, so a remedy runs as printed."""
    if reason == "missing":
        return InputError(
            f"'{identifier}' is neither a documentation site nor a file that exists"
        )
    if reason == "unversioned":
        return InputError(
            f"'{identifier}' does not say which version of the documentation "
            "it is: name one with --version, such as --version latest, or "
            f"--version {UNVERSIONED} when the documentation has no versions",
            resolution=(
                f"{command} -d {quoted_for_this_shell(identifier)} "
                f"--version {UNVERSIONED}"
            ),
        )
    return InputError(
        f"'{identifier}' is a local file, so there is no site to take a "
        "project name from: name one with --project"
    )


def _start_page_unreached(client: httpx.Client, base_url: str) -> SiteUnreached | None:
    """Why the start page gave nothing, or None when it answered.

    Asked as the crawl asks a page, through `get_within`, so a redirect is
    followed only on the start page's own site and one elsewhere is named.
    """
    try:
        answer = get_within(client, base_url, origin=origin_of(base_url))
    except OffSite as error:
        return SiteUnreached(address=base_url, moved_to=error.target)
    except httpx.HTTPError as error:
        return SiteUnreached(
            address=base_url, problem=str(error) or type(error).__name__
        )
    if answer.is_error:
        return SiteUnreached(address=base_url, status=answer.status_code)
    return None


def _pages_of_site(
    base_url: str,
    options: AddOptions,
    client: httpx.Client,
    delay: float,
    sink: EventSink,
) -> list[_Page] | AddOutcome:
    """Every page one documentation site offers, or the site refused when
    its start page could not be had."""
    project = (
        validate_project_name(options.project)
        if options.project is not None
        else project_name_from_url(base_url)
    )
    version = options.version or version_in_address(base_url)
    site = DocsSite(
        project=project,
        base_url=base_url,
        exclude=options.exclude,
        discovery=options.discovery,
        path_prefix=options.path_prefix,
    )
    found = discover_pages(
        client,
        site,
        delay=delay,
        max_pages=options.max_pages,
        max_depth=options.max_depth,
    )
    # How many pages the site turned out to have, before any is written. The
    # mode that found them is not said here: it is recorded on every page, so
    # a re-crawl reads it rather than being told it.
    sink.emit(Progress(operation="add", completed=0, total=len(found.pages)))
    if not found.pages:
        unreached = _start_page_unreached(client, base_url)
        if unreached is not None:
            # The one request whose failure explains an empty crawl, asked
            # once more only when nothing was found (#721): a host that
            # does not resolve and a start page moved to another site read
            # as an empty site before, and exited 0.
            return AddOutcome(
                identifier=base_url, outcome=Outcome.FAILED, refusal=unreached
            )
        # Otherwise the command prints `Added 0 documents` and exits 0, and
        # the four reasons that produces - an empty site, a prefix that
        # excluded everything, the wrong mode probed, a fetch that failed -
        # are indistinguishable. The prefix is carried because it is the
        # surprising one; why it surprises is said where it is worded.
        sink.emit(
            Diagnostic(
                severity=Severity.WARNING,
                detail=NoPagesDiscovered(
                    base_url=base_url,
                    mode=str(found.mode),
                    path_prefix=found.path_prefix or None,
                ),
            )
        )
    crawl = CrawlScope(
        discovery=found.mode,
        exclude=list(options.exclude),
        path_prefix=found.path_prefix,
    )
    return [
        _Page(
            key=page.key,
            project=project,
            url=page.url,
            html=found.html.get(page.url),
            base_url=base_url,
            version=version,
            release=found.version,
            crawl=crawl,
            pace=found.delay,
        )
        for page in found.pages
    ]


def _fetched_ahead(
    pages: list[_Page],
    record: Uniqueness,
    client: httpx.Client,
    options: AddOptions,
    *,
    delay: float,
    on_fetched: Callable[[object, object], None],
) -> list[_Page]:
    """`pages`, each that will ask its site for itself carrying the site's
    answer, asked for together (Brian, 2026-10-27).

    kennis's own `delay` spaces the starts of two requests to a site, with
    up to `PARALLEL_REQUESTS` in flight; a site whose robots.txt asks for
    longer (`pace` above `delay`) is asked one page at a time, that long
    after each, as before. A refresh asks with the validators the held page
    carries, as `_refreshed_page` would. A file fetched whole is left to the
    loop, since it may be a PDF for the converter; so is a held page whose
    validators cannot be read, which the loop reports.
    """
    ahead: dict[int, Validators | None] = {}
    for position, page in enumerate(pages):
        if (
            page.url is None
            or page.whole_file
            or not _requests(page, record, refresh=options.refresh)
        ):
            continue
        existing = record.identities.get(
            natural_key_for_docs(
                project=page.project, version=page.version, page=page.key
            )
        )
        if existing is None:
            ahead[position] = None
            continue
        held = _held_validators(record.paths.get(existing))
        if held is not None:
            ahead[position] = held

    by_site: dict[str, list[int]] = {}
    for position in ahead:
        url = pages[position].url
        assert url is not None
        by_site.setdefault(origin_of(url), []).append(position)

    fetched = list(pages)
    for positions in by_site.values():
        pace = max(
            (pages[position].pace or delay for position in positions), default=delay
        )

        def fetch(position: int) -> _Fetched:
            url = pages[position].url
            assert url is not None
            held = ahead[position]
            try:
                if held is None:
                    return _Fetched(page=fetch_page(client, url))
                return _Fetched(page=fetch_page_if_changed(client, url, held))
            except KennisError as error:
                return _Fetched(page=None, error=error)

        answers = fetched_in_parallel(
            positions,
            fetch,
            workers=1 if pace > delay else PARALLEL_REQUESTS,
            spacing=pace,
            on_fetched=on_fetched,
        )
        for position, answer in zip(positions, answers, strict=True):
            fetched[position] = replace(pages[position], fetched=answer)
    return fetched


def _held_validators(held_path: Path | None) -> Validators | None:
    """The validators a held page carries, or None when it cannot be read
    as a documentation page."""
    if held_path is None:
        return None
    try:
        frontmatter = read_document(held_path, collection="docs").frontmatter
    except KennisError:
        return None
    if not isinstance(frontmatter, DocsFrontmatter):
        return None
    return Validators(
        etag=frontmatter.docs.etag, last_modified=frontmatter.docs.last_modified
    )


def _requests(page: _Page, record: Uniqueness, *, refresh: bool) -> bool:
    """Whether adding `page` will ask its site for it: a held page is asked
    for again only by a refresh."""
    if page.html is not None or page.url is None:
        return False
    natural_key = natural_key_for_docs(
        project=page.project, version=page.version, page=page.key
    )
    return refresh or natural_key not in record.identities


def _add_page(
    collection: Collection,
    page: _Page,
    record: Uniqueness,
    client: httpx.Client,
    options: AddOptions,
) -> AddOutcome:
    """Fetch, convert and write one page, or say why it was not written."""
    natural_key = natural_key_for_docs(
        project=page.project, version=page.version, page=page.key
    )
    existing = record.identities.get(natural_key)
    if existing is not None:
        held = record.paths.get(existing)
        if options.refresh and held is not None:
            return _refreshed_page(page, existing, held, record, client)
        return AddOutcome(
            identifier=page.identifier,
            outcome=Outcome.UNCHANGED,
            document_id=existing,
            title=record.titles.get(existing),
            refusal=SamePage(project=page.project, key=page.key),
        )

    try:
        converted, validators = _converted_page(page, client)
    except KennisError as error:
        return AddOutcome(
            identifier=page.identifier,
            outcome=Outcome.FAILED,
            refusal=Quoted(str(error)),
        )

    title = converted.suggested_title or page.key
    document_id, path = _write_page(
        collection,
        record,
        page=page,
        converted=converted,
        validators=validators,
        title=title,
        natural_key=natural_key,
        owner=options.owner,
        pack_sha256=options.pack_sha256,
    )
    return AddOutcome(
        identifier=page.identifier,
        outcome=Outcome.ADDED,
        document_id=document_id,
        title=title,
        path=path,
    )


def _converted_page(
    page: _Page, client: httpx.Client, held: Validators | None = None
) -> tuple[Converted, Validators]:
    """The markdown for one page, from the site or from a local file, and
    what the site sent to identify that copy - nothing, for a page that was
    not fetched on its own.

    With `held`, a page the site answers is unchanged raises `_NotModified`,
    so the caller has no text to compare and nothing to write.
    """
    if page.path is not None:
        return convert_local_file(page.path), Validators()
    if page.url is None:
        raise InputError(f"'{page.key}' names neither a file nor a page")
    if page.whole_file:
        converted = convert_url(page.url, client=client)
        return replace(
            converted,
            suggested_title=converted.suggested_title
            or title_from_markdown(converted.markdown, page.key),
        ), Validators()

    if page.html is not None:
        markdown, validators = convert_page(page.html, page.url), Validators()
    elif page.fetched is not None:
        if page.fetched.error is not None:
            raise page.fetched.error
        if page.fetched.page is None:
            raise _NotModified
        markdown = page.fetched.page.markdown
        validators = page.fetched.page.validators
    else:
        fetched = (
            fetch_page_if_changed(client, page.url, held)
            if held is not None
            else fetch_page(client, page.url)
        )
        if fetched is None:
            raise _NotModified
        markdown, validators = fetched.markdown, fetched.validators
    return Converted(
        markdown=markdown,
        via="html",
        format="html",
        origin=f"url:{page.url}",
        sha256=None,
        suggested_title=title_from_markdown(markdown, page.key),
    ), validators


class _NotModified(Exception):
    """The site answered that the copy held is still current."""


@dataclass(frozen=True, slots=True)
class _Fetched:
    """One page's answer, asked for with the other pages of its site.

    `page` is None when the site answered that the copy held is current;
    `error` is why the page could not be read, raised when the page is
    converted, so its outcome reads as it did when each page was fetched
    in turn.
    """

    page: FetchedPage | None
    error: KennisError | None = None


def _refreshed_page(
    page: _Page,
    document_id: str,
    held_path: Path,
    record: Uniqueness,
    client: httpx.Client,
) -> AddOutcome:
    """Ask the site for a held page again and rewrite it where it is if its
    text changed (#489).

    By the validators the site sent last time where it sent any, so an
    unchanged page costs no body; otherwise fetched and its markdown
    compared with the body held. The identifier and the filename stay, so
    every handle and every link to the page still reaches it; the title,
    the body, the time of the fetch and the validators are the site's new
    ones.
    """
    unchanged = AddOutcome(
        identifier=page.identifier,
        outcome=Outcome.UNCHANGED,
        document_id=document_id,
        title=record.titles.get(document_id),
        refusal=SamePage(project=page.project, key=page.key),
    )
    try:
        document = read_document(held_path, collection="docs")
        frontmatter = document.frontmatter
        if not isinstance(frontmatter, DocsFrontmatter):
            raise InputError(f"'{held_path}' is not a documentation page")
        held = Validators(
            etag=frontmatter.docs.etag, last_modified=frontmatter.docs.last_modified
        )
        converted, validators = _converted_page(page, client, held)
    except _NotModified:
        return unchanged
    except KennisError as error:
        return AddOutcome(
            identifier=page.identifier,
            outcome=Outcome.FAILED,
            document_id=document_id,
            refusal=Quoted(str(error)),
        )
    if converted.markdown.rstrip("\n") == document.body.rstrip("\n"):
        return unchanged

    title = converted.suggested_title or page.key
    write_document(
        held_path,
        frontmatter=frontmatter.model_copy(
            update={
                "title": title,
                "source": frontmatter.source.model_copy(update={"at": utc_now()}),
                "docs": frontmatter.docs.model_copy(
                    update={
                        "release": page.release or frontmatter.docs.release,
                        "etag": validators.etag,
                        "last_modified": validators.last_modified,
                    }
                ),
            }
        ),
        body=converted.markdown,
    )
    record.titles[document_id] = title
    return AddOutcome(
        identifier=page.identifier,
        outcome=Outcome.CHANGED,
        document_id=document_id,
        title=title,
        path=held_path,
    )


def _write_page(
    collection: Collection,
    record: Uniqueness,
    *,
    page: _Page,
    converted: Converted,
    validators: Validators,
    title: str,
    natural_key: str,
    owner: Owner = "user",
    pack_sha256: str | None = None,
) -> tuple[str, Path]:
    """Write one page, keeping `record` current.

    The identifier is derived from the project, the version and the page
    key rather than minted, so two machines that crawl the same site write
    byte-identical frontmatter and git has nothing to resolve.

    **A name is unique within its version's folder**, not across the
    collection: every version of a site has an "Installation", and the
    collection-wide rule filed the second as "Installation (1)" (#489).
    A version's first page makes it the project's current one.
    """
    document_id = derive_id(natural_key)
    record.identifiers.add(document_id)
    record.identities[natural_key] = document_id

    target_dir = group_directory(
        collection.path,
        f"{page.project}/{page.version}" if page.version else page.project,
    )
    first_of_version = page.version is not None and not target_dir.is_dir()
    filename = unique_filename(title_filename(title), _names_in(target_dir))
    record.filenames.add(filename)

    frontmatter = DocsFrontmatter(
        id=document_id,
        title=title,
        owner=owner,
        id_from=natural_key,
        source=Source(
            origin=converted.origin,
            via=converted.via,
            format=converted.format,
            sha256=converted.sha256,
            original=converted.original_name,
            pack_sha256=pack_sha256,
            quality=converted.quality,
            reader=converted.reader,
            reader_version=converted.reader_version,
        ),
        docs=DocsPage(
            project=page.project,
            page=page.key,
            base_url=page.base_url,
            version=page.version,
            release=page.release,
            etag=validators.etag,
            last_modified=validators.last_modified,
            crawl=page.crawl,
        ),
    )

    document = write_document(
        target_dir / filename,
        frontmatter=frontmatter,
        body=converted.markdown,
    )
    record.paths[document_id] = document.md_path
    if first_of_version and page.version is not None:
        make_current_if_highest(collection.path, page.project, page.version)
    return document_id, document.md_path


def _names_in(directory: Path) -> set[str]:
    """The names documents already take in `directory`, as `.md` names: a
    wrapped document's is its folder's."""
    if not directory.is_dir():
        return set()
    return {
        child.name if child.is_file() else f"{child.name}.md"
        for child in directory.iterdir()
        if not child.name.startswith(".")
    }
