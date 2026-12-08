"""What kind of document a paper is, in biblatex's entry types (#728).

Brian, 2026-11-28: a paper records what it is - an article, a chapter, a
report, a thesis - so that a citation can say so. biblatex's types, because
they hold everything BibTeX's express: `@phdthesis` is biblatex's `@thesis`
with `type = {phdthesis}`, so either can be written from them. The type is a
field and never part of the identifier, which is frozen once the paper is
added, while a type is a description that gets corrected.

Where a type comes from, in order: what the reader gives; a `.bib` entry's
own type; the DOI registry's `type`; `online` for an arXiv paper with
neither. A paper with a local identifier has nothing else to describe it,
so its reader must give one.
"""

from __future__ import annotations

from typing import Final

from kennis.engine.errors import InputError

# biblatex's entry types (its manual, section 2.1), the regular ones and
# the `mv` and `supp` variants alike. Aliases are not here: they are
# BibTeX's names, read through `_BIBTEX_ALIASES`.
BIBLATEX_TYPES: Final[frozenset[str]] = frozenset(
    {
        "article",
        "book",
        "mvbook",
        "inbook",
        "bookinbook",
        "suppbook",
        "booklet",
        "collection",
        "mvcollection",
        "incollection",
        "suppcollection",
        "dataset",
        "manual",
        "misc",
        "online",
        "patent",
        "periodical",
        "suppperiodical",
        "proceedings",
        "mvproceedings",
        "inproceedings",
        "reference",
        "mvreference",
        "inreference",
        "report",
        "set",
        "software",
        "thesis",
        "unpublished",
        "xdata",
    }
)

# BibTeX's names that biblatex reads as another of its own (its manual,
# section 2.1.2).
_BIBTEX_ALIASES: Final[dict[str, str]] = {
    "conference": "inproceedings",
    "electronic": "online",
    "mastersthesis": "thesis",
    "phdthesis": "thesis",
    "techreport": "report",
    "www": "online",
}

# CSL's types, which doi.org answers in, as biblatex names them. A type
# not listed is `misc`: the registry said what it is, in a word biblatex
# has none for.
_CSL_TYPES: Final[dict[str, str]] = {
    "article": "online",
    "article-journal": "article",
    "article-magazine": "article",
    "article-newspaper": "article",
    "book": "book",
    "chapter": "incollection",
    "dataset": "dataset",
    "entry-dictionary": "inreference",
    "entry-encyclopedia": "inreference",
    "manuscript": "unpublished",
    "paper-conference": "inproceedings",
    "patent": "patent",
    "posted-content": "online",
    "report": "report",
    "software": "software",
    "thesis": "thesis",
    "webpage": "online",
}

# An arXiv paper with no published type: biblatex's `online` with
# `eprinttype = arxiv` is how its manual cites one.
ARXIV_ENTRY_TYPE: Final = "online"


def checked_entry_type(entry_type: str) -> str:
    """`entry_type` when it is one of biblatex's, refused otherwise.

    Only biblatex's own names, so what is stored is one name for one kind:
    `phdthesis` typed is refused, naming `thesis`, rather than stored as a
    second spelling of it.
    """
    named = entry_type.strip().lower()
    if named in BIBLATEX_TYPES:
        return named
    instead = _BIBTEX_ALIASES.get(named)
    hint = f"; biblatex calls it '{instead}'" if instead else ""
    raise InputError(
        f"'{entry_type}' is not one of biblatex's entry types{hint}",
        resolution="kennis corpus add --help",
    )


def entry_type_of_bibtex(entry_type: str) -> str | None:
    """A `.bib` entry's type as biblatex names it, or None when biblatex has
    no such type."""
    named = entry_type.strip().lower()
    if named in BIBLATEX_TYPES:
        return named
    return _BIBTEX_ALIASES.get(named)


def entry_type_of_csl(csl_type: str) -> str:
    """The DOI registry's type as biblatex names it."""
    return _CSL_TYPES.get(csl_type.strip().lower(), "misc")


__all__ = [
    "ARXIV_ENTRY_TYPE",
    "BIBLATEX_TYPES",
    "checked_entry_type",
    "entry_type_of_bibtex",
    "entry_type_of_csl",
]
