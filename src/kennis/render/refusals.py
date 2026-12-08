"""The words for each way an item can be refused, and the way out.

The counterpart of `render/diagnostics.py`, for the other union the
engine reports. `describe_refusal` is exhaustive over `Refusal` by
construction: the `match` has an arm per member and no fall-through, so
a fourteenth refusal added without a sentence is a type error rather
than a blank line in front of a user.

**The remedy is separate from the sentence.** `engine/corpus/add.py`
used to build both together - "Settle it with --identifier, or add it
as a note instead: kennis corpus add -n '<path>'" - and a command
buried mid-sentence can only be offered by a terminal, and only to
someone who will retype it. `remedies_for_refusal` returns the
commands on their own, so the command line can print them and a
graphical interface can make each one a button. It returns only
commands that run exactly as written; where the remedy needs a file
only the user can supply, it returns nothing and the sentence says what
is needed.
"""

from __future__ import annotations

from typing import Final
from urllib.parse import quote

from kennis.engine.refusals import (
    AlreadyDeclared,
    AmbiguousIdentity,
    BibliographyIncomplete,
    IdentifierNeeded,
    IdentityMismatch,
    KennisOwn,
    NameTaken,
    NoArxivText,
    NoIdentity,
    NoPublisherText,
    NotAnInput,
    NothingConverted,
    NotPortable,
    Quoted,
    Refusal,
    SameContent,
    SamePage,
    SamePaper,
    ShippedTwice,
    SiteUnreached,
    SymlinkSkipped,
    UnknownPaper,
    UnsupportedFormat,
)
from kennis.engine.shell import quoted_for_this_shell
from kennis.render.portable import describe_unportable
from kennis.render.words import count_of


def describe_refusal(refusal: Refusal) -> str:
    """One line for one refusal, with no trailing stop.

    No trailing stop and no leading capital, for the same reason
    `describe_diagnostic` has neither: a front end decides where this
    sits, and a sentence that punctuates itself cannot be embedded in
    another.
    """
    match refusal:
        case Quoted(text=text):
            return text
        case SameContent():
            return "identical content is already in this collection"
        case SamePaper():
            return "this paper is already in this collection"
        case SamePage(project=project, key=key):
            return f"already held as {project}/{key}"
        case NoIdentity():
            # Notes is a real answer here, not a consolation prize:
            # notes have no natural key by design, so a document with no
            # bibliographic identity is exactly what that collection is
            # for.
            return (
                "no arXiv id, DOI or ADS bibcode found on its first page, so "
                "it has no bibliographic identity and cannot go to "
                "literature; supply one with --identifier, or add it as a "
                "note instead"
            )
        case AmbiguousIdentity(kind=kind, values=values):
            offered = ", ".join(values)
            return (
                f"its first page offers more than one {kind} identifier "
                f"({offered}) and kennis cannot tell which names the paper; "
                f"choose one, or add it as a note instead"
            )
        case IdentityMismatch(named=named, kind=kind, stated=stated, found=found):
            offered = ", ".join(f"'{value}'" for value in found)
            return (
                f"the document at '{named}' names the {kind} {offered} and not "
                f"'{stated}', so it may not be the paper you meant; choose the "
                f"identifier it names, or if it is the paper, download it and "
                f"supply the document with -l and --identifier '{stated}'"
            )
        case NoPublisherText(
            kind=kind,
            value=value,
            asked_unpaywall=asked,
            accepted_manuscript=accepted,
            unpaywall_unanswered=unanswered,
        ):
            # Deliberately not the wording of `NoIdentity`. That one
            # means kennis does not know *what* the paper is and notes is
            # the honest home for it; this one means the paper is
            # identified perfectly well and its text is elsewhere.
            # Offering notes here would file a known paper in the wrong
            # collection.
            return _no_publisher_text(
                kind,
                value,
                asked=asked,
                accepted=accepted,
                unanswered=unanswered,
            )
        case NoArxivText(
            named=named, arxiv_id=arxiv_id, declined=declined, unreached=True
        ):
            return (
                f"{_arxiv_unreached(named, declined)}; add it again once the "
                f"network is back, or supply the document with -l and "
                f"--identifier '{arxiv_id}'"
            )
        case NoArxivText(named=named, arxiv_id=arxiv_id, declined=declined):
            said = f" ({declined})" if declined else ""
            return (
                f"arXiv has no rendering of '{named}' to fetch{said}; supply "
                f"the document with -l and --identifier '{arxiv_id}'"
            )
        case NotAnInput(identifier=identifier):
            return (
                f"'{identifier}' is not an existing file, a URL, an arXiv "
                f"identifier, a DOI or an ADS bibcode"
            )
        case BibliographyIncomplete(name=name, citekeys=citekeys):
            listed = ", ".join(citekeys)
            return (
                f"{count_of(len(citekeys), 'entry', 'entries')} of '{name}' "
                f"name no document and no arXiv identifier ({listed}), so "
                f"nothing from it was added; give each one a `file =` field, "
                f"or remove it"
            )
        case NothingConverted(name=name, problem=problem):
            if problem:
                return f"could not convert '{name}': {problem}"
            return (
                f"no markdown was produced for '{name}'; the file may be "
                f"empty, encrypted, or an unsupported variant"
            )
        case SymlinkSkipped():
            return "a symbolic link, which the walk does not follow"
        case KennisOwn():
            return "kennis's own files, which are never added to the corpus"
        case UnsupportedFormat(suffix=suffix):
            return f"unsupported file type '{suffix}'"
        case AlreadyDeclared(named=named):
            return f"this pack already declares {named}"
        case IdentifierNeeded(named=named):
            return (
                f"'{named}' does not say which paper it is; supply its arXiv "
                f"identifier, DOI or ADS bibcode with --identifier"
            )
        case NameTaken(named=named, copy=copy):
            return (
                f"{copy} is already in the pack and is not '{named}'; rename "
                f"one of them"
            )
        case ShippedTwice(path=path, other=other):
            return (
                f"{path} and {other} would both ship it, so a file under them "
                "would have two destinations"
            )
        case NotPortable(path=path, problem=problem):
            return describe_unportable(path, problem)
        case SiteUnreached(
            address=address, moved_to=moved_to, status=status, problem=problem
        ):
            if moved_to is not None:
                return (
                    f"'{address}' moves to '{moved_to}', on another site, which "
                    "a crawl does not follow"
                )
            if status is not None:
                return f"'{address}' answered {status}, so there was nothing to crawl"
            return f"'{address}' could not be reached: {problem}"
        case UnknownPaper(arxiv_id=arxiv_id):
            return f"arXiv has no paper '{arxiv_id}'; check the identifier"


def refusal_fact(refusal: Refusal) -> str:
    """What happened, without the terminal's way out.

    `describe_refusal` ends several sentences with what to type - `-l`,
    `--identifier`, "supply that address the same way" - which a reader
    of the window has nowhere to type. The window says this instead and
    offers each way out as a control (`gui/repairs.py`). A test holds
    every refusal to naming no flag here, and to stating the same fact
    as the terminal's sentence begins with.
    """
    match refusal:
        case NoIdentity():
            return (
                "no arXiv id, DOI or ADS bibcode found on its first page, so "
                "it has no bibliographic identity and cannot go to literature"
            )
        case IdentityMismatch(named=named, kind=kind, stated=stated, found=found):
            offered = ", ".join(f"'{value}'" for value in found)
            return (
                f"the document at '{named}' names the {kind} {offered} and not "
                f"'{stated}', so it may not be the paper you meant"
            )
        case NoPublisherText(
            kind=kind,
            value=value,
            asked_unpaywall=asked,
            accepted_manuscript=accepted,
            unpaywall_unanswered=unanswered,
        ):
            said = _no_publisher_fact(kind, value, asked=asked, unanswered=unanswered)
            if accepted is not None:
                said += (
                    f". The authors' accepted manuscript is open at {accepted} "
                    f"and may differ from the published paper"
                )
            return said
        case NoArxivText(named=named, declined=declined, unreached=True):
            return _arxiv_unreached(named, declined)
        case NoArxivText(named=named, declined=declined):
            said = f" ({declined})" if declined else ""
            return f"arXiv has no rendering of '{named}' to fetch{said}"
        case IdentifierNeeded(named=named):
            return f"'{named}' does not say which paper it is"
        case (
            Quoted()
            | SameContent()
            | SamePaper()
            | SamePage()
            | AmbiguousIdentity()
            | NotAnInput()
            | BibliographyIncomplete()
            | NothingConverted()
            | SymlinkSkipped()
            | KennisOwn()
            | UnsupportedFormat()
            | AlreadyDeclared()
            | NameTaken()
            | ShippedTwice()
            | NotPortable()
            | SiteUnreached()
            | UnknownPaper()
        ):
            # Nothing in these to type: the sentence is the fact.
            return describe_refusal(refusal)


def remedies_for_refusal(refusal: Refusal) -> tuple[str, ...]:
    """The commands that would resolve it, each runnable as written.

    Empty for a refusal with no command-shaped remedy, which is most of
    them: a duplicate needs nothing done, and a paper whose text sits
    behind a publisher needs a file kennis cannot name. Rules.md 4.4
    forbids printing an instruction that fails, and a command with
    `<file>` in it fails.
    """
    match refusal:
        case NoIdentity(named=named) | AmbiguousIdentity(named=named):
            # The unambiguous half of the two ways out. Offering
            # `--identifier` as a command would mean choosing a value on
            # the user's behalf, and for an ambiguous page that is
            # choosing which paper this is.
            return (f"kennis corpus add -n {quoted_for_this_shell(named)}",)
        case SiteUnreached(moved_to=moved_to) if moved_to is not None:
            return (f"kennis corpus add -d {quoted_for_this_shell(moved_to)}",)
        case NothingConverted(
            on_graphics_card=True, path=path, collection=collection, group=group
        ) if path and collection:
            # The same add on the CPU, which converted both of #696's
            # textbooks; the setting is left as it is.
            grouped = f" --group {quoted_for_this_shell(group)}" if group else ""
            return (
                f"kennis corpus add --collection {collection}{grouped} "
                f"--device cpu {quoted_for_this_shell(path)}",
            )
        case (
            Quoted()
            | SameContent()
            | SamePaper()
            | SamePage()
            | IdentityMismatch()
            | NoPublisherText()
            | NoArxivText()
            | NotAnInput()
            | BibliographyIncomplete()
            | NothingConverted()
            | SymlinkSkipped()
            | KennisOwn()
            | UnsupportedFormat()
            | AlreadyDeclared()
            | IdentifierNeeded()
            | NameTaken()
            | ShippedTwice()
            | NotPortable()
            | SiteUnreached()
            | UnknownPaper()
        ):
            return ()


def choices_for_refusal(refusal: Refusal) -> tuple[str, ...]:
    """One command per candidate, for the reader to choose among (#434).

    Not a remedy: `remedies_for_refusal` holds what is right whichever
    way the reader decides, and a single `--identifier` there would be
    kennis deciding which paper this is. Every candidate, in the page's
    order, is the terminal's form of the window's radios with none
    checked; each runs as printed.
    """
    match refusal:
        case AmbiguousIdentity(named=named, values=values):
            return tuple(
                f"kennis corpus add --identifier {quoted_for_this_shell(value)} "
                f"{quoted_for_this_shell(named)}"
                for value in values
            )
        case IdentityMismatch(named=named, found=found):
            return tuple(
                f"kennis corpus add -l --identifier {quoted_for_this_shell(value)} "
                f"{quoted_for_this_shell(named)}"
                for value in found
            )
        case _:
            return ()


# Where a reader opens a paper to download it, by the kind of identifier.
_PAPER_PAGES: Final[dict[str, str]] = {
    "doi": "https://doi.org/{}",
    "bibcode": "https://ui.adsabs.harvard.edu/abs/{}/abstract",
}


def paper_page(kind: str, value: str) -> str:
    """Where a reader opens a paper to download it.

    The value is quoted with only its own slashes kept: a DOI may hold
    `#` or `?`, which would end or reshape the address.
    """
    return _PAPER_PAGES.get(kind, "{}").format(quote(value, safe="/"))


def _arxiv_unreached(named: str, declined: str | None) -> str:
    said = f" ({declined})" if declined else ""
    return f"arXiv could not be reached, so '{named}' was not fetched{said}"


def _no_publisher_fact(
    kind: str, value: str, *, asked: bool, unanswered: str | None = None
) -> str:
    named = "the DOI" if kind == "doi" else "the ADS bibcode"
    if unanswered is not None:
        # Not "knows no open copy": nothing was learned either way (#721).
        return (
            f"kennis has no copy of {named} '{value}' it can fetch: "
            f"Unpaywall {unanswered}"
        )
    return f"kennis has no copy of {named} '{value}' it can fetch" + (
        ": Unpaywall knows no open copy of the published paper" if asked else ""
    )


def _no_publisher_text(
    kind: str,
    value: str,
    *,
    asked: bool,
    accepted: str | None,
    unanswered: str | None = None,
) -> str:
    """A paper kennis has no copy of, with where to get one and how to add
    it - and, where there is one, the manuscript it would not take unasked.
    """
    page = paper_page(kind, value)
    said = (
        _no_publisher_fact(kind, value, asked=asked, unanswered=unanswered)
        + f"; download it from {page} and supply the document with -l and "
        f"--identifier '{value}'"
    )
    if accepted is not None:
        said += (
            f". The authors' accepted manuscript is open at {accepted} and may "
            f"differ from the published paper; if it will do, supply that "
            f"address the same way"
        )
    elif unanswered is not None:
        said += ". Or add it again once Unpaywall answers, and kennis will ask it again"
    elif kind == "doi" and not asked:
        said += (
            ". Or set literature.unpaywall_email, and kennis will look for a "
            "free, legal copy"
        )
    return said


# Asking for a paper kennis could not fetch, once the job that tried is
# done (Brian, 2026-10-26). The page is named because the person may be
# able to download the paper there when kennis may not.
PATH_QUESTION: Final = "Path to the file you downloaded, or Enter to skip: "


def describe_asking(count: int) -> str:
    """The line above the questions."""
    return (
        f"{count_of(count, 'paper')} had no copy kennis may fetch; give a "
        "file you downloaded for each, or press Enter to skip it"
    )


def describe_wanted_paper(kind: str, value: str) -> str:
    """Which paper is wanted, and where to look for it."""
    return (
        f"{_paper_name(kind, value)}: its page is {paper_page(kind, value)}, "
        "where you may be able to download it through your institution's "
        "access"
    )


def describe_skipped_paper(*, again: bool) -> str:
    """What an empty answer did."""
    if again:
        return "skipped; the next sync asks again"
    return "skipped"


def describe_not_a_file(answer: str) -> str:
    return f"'{answer}' is not a file"


def _paper_name(kind: str, value: str) -> str:
    named = {"doi": "the DOI", "arxiv": "the arXiv paper", "bibcode": "the ADS bibcode"}
    return f"{named.get(kind, kind)} {value}"


__all__ = [
    "PATH_QUESTION",
    "choices_for_refusal",
    "describe_asking",
    "describe_not_a_file",
    "describe_refusal",
    "describe_skipped_paper",
    "describe_wanted_paper",
    "paper_page",
    "refusal_fact",
    "remedies_for_refusal",
]
