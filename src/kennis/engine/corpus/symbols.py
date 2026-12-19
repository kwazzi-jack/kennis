"""Maths symbols MinerU keeps as control characters, named from the PDF (#776).

A journal's maths fonts name each glyph (`Delta1`) but their `ToUnicode`
table maps several to control characters, which MinerU keeps: "\\x10t the
integration time" in a note, drawn as "t the integration time".
`textlayer.read_text_layer` learns, from the PDF's own fonts, what each run
of such characters stands for; `restore_symbols` writes that into the
markdown.

**Never a guess.** A code means one symbol in one font and another in the
next (0x10 is Delta in MathTime's italic and an angle bracket in its symbol
font). A run is named by its codes when they mean one thing throughout the
document, else by the word beside it when that word sees only one meaning;
otherwise it becomes U+FFFD, the replacement character, and is counted. A
wrong symbol reads as the paper's own; the replacement character reads as
something missing, and the count is reported.

**Names through pypdf.** Its table holds the Adobe Glyph List and TeX's
names, 17,000 in all. TeX fonts add a variant number (`Delta1`, `Gamma1`),
which is dropped when the full name is unknown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from pypdf._codecs import adobe_glyphs

if TYPE_CHECKING:
    from kennis.engine.corpus.textlayer import TextLayer

# C0 controls except tab, line feed and carriage return, which are text.
_CONTROL: Final = "\x00-\x08\x0b\x0c\x0e-\x1f"
CONTROL_RUN: Final = re.compile(f"[{_CONTROL}]+")
_WORD: Final = re.compile(rf"[^\s{_CONTROL}]+")

# How far either side of a run a neighbouring word is looked for.
_NEIGHBOURHOOD: Final = 40

# What a run nobody can name becomes: visible, and not a line break.
UNNAMED: Final = "\ufffd"

# Names in journal maths fonts that pypdf's table lacks.
_MISSING_NAMES: Final = {"greaterorsimilar": "\u2273"}

# A TeX font's variant number, or a glyph name's `.suffix`.
_VARIANT: Final = re.compile(r"(?:\d+|\.\w+)$")


@dataclass(frozen=True, slots=True)
class SymbolRepair:
    """The markdown with its control characters named, and how many runs
    were named (`restored`) or written as U+FFFD (`unnamed`)."""

    text: str
    restored: int
    unnamed: int


def symbol_named(glyph_name: str) -> str | None:
    """The character a glyph name stands for, or None for a name nobody
    knows. `Delta1` is tried as itself and then as `Delta`."""
    if not glyph_name:
        return None
    for candidate in (glyph_name, _VARIANT.sub("", glyph_name)):
        found = _MISSING_NAMES.get(candidate) or adobe_glyphs.get(f"/{candidate}")
        if found:
            return found
    return None


def neighbours(text: str, start: int, end: int) -> tuple[str, str]:
    """The word just before `start` and just after `end`, empty where none
    lies within reach; control characters count as spaces."""
    before = _WORD.findall(text[max(0, start - _NEIGHBOURHOOD) : start])
    after = _WORD.findall(text[end : end + _NEIGHBOURHOOD])
    return (before[-1] if before else "", after[0] if after else "")


def restore_symbols(markdown: str, layer: TextLayer) -> SymbolRepair:
    """Name each run of control characters in `markdown` from `layer`."""
    restored = 0
    unnamed = 0

    def named(match: re.Match[str]) -> str:
        nonlocal restored, unnamed
        symbol = _symbol_for(markdown, match, layer)
        if symbol is None:
            unnamed += 1
            return UNNAMED * len(match.group())
        restored += 1
        return symbol

    text = CONTROL_RUN.sub(named, markdown)
    return SymbolRepair(text=text, restored=restored, unnamed=unnamed)


def _symbol_for(markdown: str, match: re.Match[str], layer: TextLayer) -> str | None:
    codes = match.group()
    meanings = layer.by_codes.get(codes, frozenset())
    if len(meanings) == 1:
        return next(iter(meanings))
    if not meanings:
        return None
    before, after = neighbours(markdown, match.start(), match.end())
    told: set[str] = set()
    for key in ((codes, "before", before), (codes, "after", after)):
        seen = layer.by_neighbour.get(key, frozenset())
        if len(seen) == 1:
            told.update(seen)
    return next(iter(told)) if len(told) == 1 else None
