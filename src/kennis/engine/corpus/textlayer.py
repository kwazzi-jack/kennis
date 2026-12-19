"""A PDF's own text layer, read once for every repair made against it.

Two repairs use it: ligatures (`ligatures.py`), which need the words the
PDF holds, and maths symbols (`symbols.py`, #776), which need what the
PDF's fonts call the characters its `ToUnicode` table misreports.

**What misreports them.** A journal's maths fonts - MathTime, the AMS
symbol fonts - name each glyph in their encoding (`Delta1`,
`lessorsimilar`), but their `ToUnicode` table maps several to control
characters. pdfium follows `ToUnicode`, and so does MinerU, which keeps the
control character in its markdown: a note held "\\x10t the integration
time", drawn by every reader as "t the integration time". 15 of the 54
papers in one corpus held such characters.

**Only a page with something to name costs more.** Every page's text is
read once, for the vocabulary, as before. A page whose text holds a
control character also has its fonts' encodings read, with pypdf, once per
font; a PDF without one is never opened by pypdf at all.

**A character index is not a text index.** pdfium's text holds characters
it generated (line ends) and drops others, so the position of a control
character in the text is turned into pdfium's index of it before its font
is asked for: on one review 35 of 112 positions differed.
"""

from __future__ import annotations

import ctypes
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal

import pypdfium2
import pypdfium2.raw as pdfium
from pypdf import PdfReader
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject

from kennis.engine.corpus.ligatures import page_words
from kennis.engine.corpus.symbols import CONTROL_RUN, neighbours, symbol_named

type Side = Literal["before", "after"]

# The longest font name pdfium is asked for, in bytes. A PDF font name is a
# PostScript name, at most 127 characters by the PostScript limit.
_FONT_NAME_BYTES: Final = 256


@dataclass(frozen=True, slots=True)
class TextLayer:
    """What a PDF's text layer says, for repairs made against it.

    `by_codes` maps a run of control characters to every symbol sequence
    the PDF's fonts name it as, anywhere in the document; `by_neighbour`
    narrows that to the runs with a given word on one side. A run naming
    one sequence is named; one naming two is told apart by a neighbour, or
    not at all.
    """

    vocabulary: frozenset[str]
    by_codes: dict[str, frozenset[str]] = field(default_factory=dict)
    by_neighbour: dict[tuple[str, Side, str], frozenset[str]] = field(
        default_factory=dict
    )


def read_text_layer(pdf_path: Path) -> TextLayer:
    """The PDF's vocabulary, and the names of the characters it misreports.

    **Closed explicitly.** A `PdfDocument` sits in a reference cycle, so
    an unclosed one holds the file until a collection happens to run -
    in the window, for as long as it is open, and on Windows the source
    cannot be moved meanwhile. One that reaches exit is listed on stderr
    by pypdfium2, after a `corpus add` that succeeded. Closing the
    document closes its pages and text pages with it.
    """
    words: set[str] = set()
    by_codes: dict[str, set[str]] = defaultdict(set)
    by_neighbour: dict[tuple[str, Side, str], set[str]] = defaultdict(set)
    fonts = _FontNames(pdf_path)
    with pypdfium2.PdfDocument(pdf_path) as document:
        for page_number, page in enumerate(document):
            textpage = page.get_textpage()
            text = textpage.get_text_range()
            words.update(page_words(text))
            for run in CONTROL_RUN.finditer(text):
                named = _named_run(textpage, text, run, fonts.of_page(page_number))
                if named is None:
                    continue
                by_codes[run.group()].add(named)
                before, after = neighbours(text, run.start(), run.end())
                by_neighbour[(run.group(), "before", before)].add(named)
                by_neighbour[(run.group(), "after", after)].add(named)
    return TextLayer(
        vocabulary=frozenset(words),
        by_codes={codes: frozenset(named) for codes, named in by_codes.items()},
        by_neighbour={key: frozenset(named) for key, named in by_neighbour.items()},
    )


def _named_run(
    textpage: pdfium.FPDF_TEXTPAGE,
    text: str,
    run: re.Match[str],
    names: dict[str, dict[int, str]],
) -> str | None:
    """The symbols a run of control characters stands for, or None when any
    of its characters' fonts names nothing known."""
    symbols: list[str] = []
    for position in range(run.start(), run.end()):
        index = pdfium.FPDFText_GetCharIndexFromTextIndex(textpage, position)
        font = _font_of(textpage, index)
        symbol = symbol_named(names.get(font, {}).get(ord(text[position]), ""))
        if symbol is None:
            return None
        symbols.append(symbol)
    return "".join(symbols)


def _font_of(textpage: pdfium.FPDF_TEXTPAGE, index: int) -> str:
    """The base name of the font that draws character `index`, without a
    subset's `ABCDEF+` prefix, which pypdf's names carry and pdfium's may."""
    buffer = ctypes.create_string_buffer(_FONT_NAME_BYTES)
    flags = ctypes.c_int()
    pdfium.FPDFText_GetFontInfo(
        textpage, index, buffer, _FONT_NAME_BYTES, ctypes.byref(flags)
    )
    return _unsubset(buffer.value.decode("latin-1"))


def _unsubset(name: str) -> str:
    return name.lstrip("/").split("+")[-1]


class _FontNames:
    """Each font's code -> glyph name, from its encoding's `/Differences`,
    read from a page's resources only when that page is asked for."""

    def __init__(self, pdf_path: Path) -> None:
        self._pdf_path = pdf_path
        self._reader: PdfReader | None = None
        self._names: dict[str, dict[int, str]] = {}
        self._pages_read: set[int] = set()

    def of_page(self, page_number: int) -> dict[str, dict[int, str]]:
        if page_number not in self._pages_read:
            self._pages_read.add(page_number)
            if self._reader is None:
                self._reader = PdfReader(self._pdf_path)
            self._read(self._reader, page_number)
        return self._names

    def _read(self, reader: PdfReader, page_number: int) -> None:
        resources = reader.pages[page_number].get("/Resources")
        fonts = resources.get_object().get("/Font") if resources is not None else None
        if fonts is None:
            return
        for reference in fonts.get_object().values():
            font = reference.get_object()
            if not isinstance(font, DictionaryObject):
                continue
            base = _unsubset(str(font.get("/BaseFont", "")))
            if base in self._names:
                continue
            self._names[base] = _differences(font)


def _differences(font: DictionaryObject) -> dict[int, str]:
    """A font's code -> glyph name from its encoding's `/Differences`: a list
    of a starting code followed by the names of it and the codes after."""
    encoding = font.get("/Encoding")
    encoding = encoding.get_object() if encoding is not None else None
    if not isinstance(encoding, DictionaryObject):
        return {}
    differences = encoding.get("/Differences")
    differences = differences.get_object() if differences is not None else None
    if not isinstance(differences, ArrayObject):
        return {}
    names: dict[int, str] = {}
    code = 0
    for item in differences:
        item = item.get_object()
        if isinstance(item, NumberObject):
            code = int(item)
        elif isinstance(item, NameObject):
            names[code] = str(item).lstrip("/")
            code += 1
    return names
