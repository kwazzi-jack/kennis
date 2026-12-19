"""A PDF whose fonts name a glyph their `ToUnicode` misreports (#776).

What the MathTime and AMS fonts of a journal's PDF do: the font's encoding
names code 0x10 `Delta1`, and its `ToUnicode` maps 0x10 to U+0010, so
pdfium - and MinerU - read a control character where the page shows Delta.
reportlab draws the text in a standard font, and pypdf rewrites that font's
encoding and `ToUnicode` to say so.
"""

from __future__ import annotations

from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)

# Drawn where code 0x10 is wanted.
MARKER = b"`"


def _to_unicode(codes: dict[int, str]) -> DecodedStreamObject:
    """A CMap mapping each of `codes` to itself, and printable ASCII to
    itself, so only the named codes come out as control characters."""
    ranges = [f"<{code:02X}> <{code:02X}> <{code:04X}>" for code in sorted(codes)]
    ranges.append("<20> <7E> <0020>")
    cmap = (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
        "/CMapName /Misreporting def /CMapType 2 def\n"
        "1 begincodespacerange <00> <FF> endcodespacerange\n"
        f"{len(ranges)} beginbfrange\n" + "\n".join(ranges) + "\nendbfrange\n"
        "endcmap CMapName currentdict /CMap defineresource pop end end\n"
    )
    stream = DecodedStreamObject()
    stream.set_data(cmap.encode("ascii"))
    return stream


def a_misreporting_pdf(
    path: Path,
    lines: list[tuple[str, str]],
    names: dict[str, dict[int, str]],
) -> Path:
    """A one-page PDF drawing each of `lines` as (font, text), whose fonts
    name the codes in `names` - font -> code -> glyph name - and report
    each of those codes as the control character of the same number.

    A backtick in a line is drawn as code 0x10: reportlab draws a control
    character as a black square, so the byte is put into the page's content
    stream afterwards."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    path.parent.mkdir(parents=True, exist_ok=True)
    drawn = path.with_suffix(".drawn.pdf")
    page = canvas.Canvas(str(drawn), pagesize=A4)
    height = 760
    for font, text in lines:
        page.setFont(font, 11)
        page.drawString(72, height, text)
        height -= 18
    page.save()

    writer = PdfWriter(clone_from=PdfReader(drawn))
    contents = writer.pages[0].get_contents()
    assert contents is not None
    drawn_bytes = contents.get_data()
    # A PDF meant to misreport something must hold the code it misreports.
    assert MARKER in drawn_bytes or not names, "the marker must reach the page"
    contents.set_data(drawn_bytes.replace(MARKER, b"\\020"))
    writer.pages[0].replace_contents(contents)
    fonts = writer.pages[0]["/Resources"]["/Font"]
    for reference in fonts.values():
        font = reference.get_object()
        base = str(font["/BaseFont"]).lstrip("/")
        codes = names.get(base)
        if not codes:
            continue
        differences = ArrayObject()
        for code, name in sorted(codes.items()):
            differences.extend([NumberObject(code), NameObject(f"/{name}")])
        font[NameObject("/Encoding")] = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Encoding"),
                NameObject("/BaseEncoding"): NameObject("/WinAnsiEncoding"),
                NameObject("/Differences"): differences,
            }
        )
        font[NameObject("/ToUnicode")] = writer._add_object(_to_unicode(codes))
    with path.open("wb") as written:
        writer.write(written)
    drawn.unlink()
    return path
