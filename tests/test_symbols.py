"""Maths symbols MinerU keeps as control characters, named from the PDF (#776).

A journal's maths fonts name their glyphs (`Delta1`, `lessorsimilar`) but
map them, in `ToUnicode`, to control characters. pdfium and MinerU follow
`ToUnicode`, so a note held "\\x10t the integration time", which every
reader draws as "t the integration time".
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kennis.engine.corpus import textlayer
from kennis.engine.corpus.symbols import restore_symbols, symbol_named
from kennis.engine.corpus.textlayer import read_text_layer
from misreporting_pdf import a_misreporting_pdf

DELTA = "\u2206"
ANGLE = "\u27e8"
UNNAMED = "\ufffd"

POLARISATIONS = "the number of polarisations, `t the integration time"
FUNCTION = "the correlation function `S(t) here"


def one_font(tmp_path: Path) -> Path:
    return a_misreporting_pdf(
        tmp_path / "paper.pdf",
        [("Helvetica", POLARISATIONS)],
        {"Helvetica": {16: "Delta1"}},
    )


def two_fonts(tmp_path: Path) -> Path:
    """Code 0x10 is Delta in one font and an angle bracket in the other, as
    in MathTime's italic and symbol fonts."""
    return a_misreporting_pdf(
        tmp_path / "paper.pdf",
        [("Helvetica", POLARISATIONS), ("Courier", FUNCTION)],
        {"Helvetica": {16: "Delta1"}, "Courier": {16: "angbracketleft"}},
    )


def as_mineru_wrote(line: str) -> str:
    return line.replace("`", "\x10")


def test_a_symbol_the_font_names_is_put_back_where_mineru_kept_its_code(
    tmp_path: Path,
):
    layer = read_text_layer(one_font(tmp_path))

    repair = restore_symbols(as_mineru_wrote(POLARISATIONS), layer)

    assert repair.text == f"the number of polarisations, {DELTA}t the integration time"
    assert (repair.restored, repair.unnamed) == (1, 0)


def test_a_code_two_fonts_use_differently_is_named_by_its_neighbouring_word(
    tmp_path: Path,
):
    layer = read_text_layer(two_fonts(tmp_path))
    markdown = f"{as_mineru_wrote(POLARISATIONS)}\n\n{as_mineru_wrote(FUNCTION)}"

    repair = restore_symbols(markdown, layer)

    assert f"polarisations, {DELTA}t the" in repair.text
    assert f"function {ANGLE}S(t) here" in repair.text
    assert (repair.restored, repair.unnamed) == (2, 0)


def test_a_code_named_two_ways_with_no_telling_neighbour_is_not_guessed(
    tmp_path: Path,
):
    """A wrong symbol reads as the paper's; the replacement mark reads as
    something missing."""
    layer = read_text_layer(two_fonts(tmp_path))

    repair = restore_symbols("words the PDF never had \x10 around it", layer)

    assert repair.text == f"words the PDF never had {UNNAMED} around it"
    assert (repair.restored, repair.unnamed) == (0, 1)


def test_a_code_the_pdf_does_not_name_is_shown_and_counted(tmp_path: Path):
    """Left as it was, a control character draws as nothing and counts as a
    line break where Python splits lines (#769)."""
    layer = read_text_layer(one_font(tmp_path))

    repair = restore_symbols("a symbol \x11 the font never named", layer)

    assert repair.text == f"a symbol {UNNAMED} the font never named"
    assert (repair.restored, repair.unnamed) == (0, 1)


def test_text_without_control_characters_is_returned_as_it_was(tmp_path: Path):
    layer = read_text_layer(one_font(tmp_path))
    clean = "line one\nline two\twith a tab\r\n"

    repair = restore_symbols(clean, layer)

    assert repair.text == clean
    assert (repair.restored, repair.unnamed) == (0, 0)


def test_a_pdf_without_control_characters_is_not_read_for_its_fonts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The fonts are read only for a page that has something to name, so an
    ordinary paper costs the one pdfium pass the vocabulary already made."""

    def refused(*arguments: object, **options: object) -> None:
        raise AssertionError("the fonts were read for a PDF with nothing to name")

    monkeypatch.setattr(textlayer, "PdfReader", refused)
    plain = a_misreporting_pdf(
        tmp_path / "plain.pdf", [("Helvetica", "plain words")], {}
    )

    layer = read_text_layer(plain)

    assert "plain" in layer.vocabulary


@pytest.mark.parametrize(
    ("name", "symbol"),
    [
        ("Delta1", DELTA),
        ("Gamma1", "\u0393"),
        ("prime", "\u2032"),
        ("lessmuch", "\u226a"),
        ("greatermuch", "\u226b"),
        ("lessorsimilar", "\u2272"),
        ("greaterorsimilar", "\u2273"),
        ("angbracketleft", ANGLE),
        ("similar", "\u223c"),
    ],
)
def test_the_glyph_names_journal_maths_fonts_use_are_known(name: str, symbol: str):
    """Through pypdf's table, which a pypdf release could move: this says so
    before a note does."""
    assert symbol_named(name) == symbol


def test_a_name_nobody_knows_names_nothing():
    assert symbol_named("glyph1234") is None
