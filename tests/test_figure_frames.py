"""A figure is drawn in a frame that says it is loading, and says so in
words if it never arrives (Brian, 2026-12-01, #735).

Without the frame, the browser draws its broken-image icon and the alt
text until the bytes arrive, and keeps them if they never do. The frame
and its sentence are the renderer's, so a search passage gets them too;
`static/figures.js` only moves the state.

The expectations are written by hand (#373).
"""

from __future__ import annotations

from pathlib import Path

from bs4 import BeautifulSoup, Tag

from kennis.render.html import IMAGE_UNLOADED, to_html

REMOTE = "![a remote figure](https://figures.example/one.png)\n"
HELD = "![a held figure](fig-0123456789abcdef.png)\n"
STATIC = Path(__file__).parent.parent / "src" / "kennis" / "gui" / "static"
SCRIPT = STATIC / "figures.js"


def frames_of(rendered: str) -> list[Tag]:
    return BeautifulSoup(rendered, "html.parser").select("span.figure-frame")


def test_a_remote_figure_is_framed_as_loading():
    (frame,) = frames_of(to_html(REMOTE, load_remote_images=True))

    assert frame.get("data-figure-state") == "loading"
    image = frame.find("img")
    assert isinstance(image, Tag)
    assert image.get("src") == "https://figures.example/one.png"
    assert image.get("loading") == "lazy"


def test_a_remote_figure_s_frame_says_which_host_failed():
    (frame,) = frames_of(to_html(REMOTE, load_remote_images=True))

    (failed,) = frame.select(".figure-failed")
    assert failed.has_attr("hidden")
    assert f"{IMAGE_UNLOADED} figures.example" in failed.get_text()
    assert "a remote figure" in failed.get_text()


def test_a_held_figure_is_framed_too():
    rendered = to_html(HELD, figure_address=lambda name: f"/figure/notes/x/{name}")

    (frame,) = frames_of(rendered)
    assert frame.get("data-figure-state") == "loading"
    assert frame.select("img.figure")


def test_a_blocked_figure_is_not_framed():
    """Nothing will load, so nothing says it is loading."""
    assert frames_of(to_html(REMOTE)) == []


def test_the_script_moves_the_state_and_writes_no_words():
    """The words are the renderer's (#367's rule for the window)."""
    script = SCRIPT.read_text(encoding="utf-8")
    code = "\n".join(
        line for line in script.splitlines() if not line.lstrip().startswith("//")
    )

    for state in ('"loaded"', '"failed"'):
        assert state in code
    assert "could not" not in code
