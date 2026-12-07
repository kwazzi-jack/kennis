"""A caption sits centred under its figure, as wide as the figure but
never narrower than a readable measure, its lines left-justified; and a
figure arXiv's HTML lacks holds its words inside its box (Brian,
2026-12-03, #738). Measured in a browser, because widths are the claim.

The figures' host is answered by Playwright; nothing reaches a real host
(#665).
"""

from __future__ import annotations

import os
import struct
import threading
import zlib
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
from click.testing import CliRunner

from kennis.cli.__main__ import main
from kennis.context import existing_corpus
from kennis.engine.corpus.collection import Collection
from kennis.gui.app import new_token
from kennis.service.app import build_service_app
from kennis.service.serve import ANY_PORT, HOST, port_of

playwright = pytest.importorskip("playwright.sync_api")

pytestmark = pytest.mark.browser

_WAIT_MS = 10_000
# Written by hand: the narrowest a caption is drawn, in CSS pixels
# (24rem at the browser's 16px), and the image's own size.
FLOOR_PX = 384
WIDE = (640, 120)
# A pixel's tolerance for layout rounding.
ROUNDING = 1.5
# The least space above a figure object, in CSS pixels (1.25rem).
LEAST_SPACE_ABOVE = 20


def png(width: int, height: int) -> bytes:
    """A grey PNG of this size, built by hand so the test needs no imaging
    library."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return (
            struct.pack(">I", len(data))
            + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    rows = b"".join(b"\x00" + b"\x80" * width for _ in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


CAPTION = (
    "Figure 2: Example frames from fitting a video with siren and ReLU-MLPs. "
    "Our approach faithfully reconstructs fine details like the whiskers, "
    "and the mean PSNR over all frames is reported beside each."
)


@pytest.fixture
def served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[str, str]]:
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    run = CliRunner()
    assert run.invoke(main, ["corpus", "init"]).exit_code == 0
    source = tmp_path / "sources" / "captions.md"
    source.parent.mkdir(parents=True)
    source.write_text(
        "# Captions\n\nBefore.\n\n"
        "![Refer to caption](https://arxiv.org/html/1812.06162)\n\n"
        f"{CAPTION}\n\nBetween.\n\n"
        "![wide](https://figures.example/wide.png)\n\n"
        f"{CAPTION}\n\nAfter.\n",
        encoding="utf-8",
    )
    assert run.invoke(main, ["corpus", "add", "-n", str(source)]).exit_code == 0
    (note,) = (
        Collection(root=existing_corpus().corpus_root, name="notes")
        .contents()
        .documents
    )
    token = new_token()
    app = build_service_app(
        token, existing_corpus().corpus_root, on_stop=threading.Event().set
    )
    server = uvicorn.Server(
        uvicorn.Config(app, host=HOST, port=ANY_PORT, log_level="warning")
    )
    runner = threading.Thread(target=server.run, daemon=True)
    runner.start()
    base = f"http://{HOST}:{port_of(server)}"
    yield f"{base}/?token={token}", f"{base}/document/notes/{note.id}"
    app.state.presence.end()
    server.should_exit = True
    runner.join(timeout=10)


type Box = dict[str, float]


def box_of(page: playwright.Page, selector: str) -> Box:
    box = page.locator(selector).bounding_box()
    assert box is not None, selector
    return box


def centre(box: Box) -> float:
    return box["x"] + box["width"] / 2


def test_captions_sit_centred_under_their_figures(served: tuple[str, str]) -> None:
    address, document = served
    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=os.environ.get("KENNIS_TEST_CHROMIUM") or None
        )
        # Opened narrow, where the image is drawn narrower than its own
        # width, then widened: a caption measured once would keep the
        # narrow width, while the column's cap hides a failure to follow a
        # narrowing (Brian asked, 2026-12-03, whether it scales).
        page = browser.new_context(viewport={"width": 1000, "height": 900}).new_page()
        page.route(
            "https://figures.example/**",
            lambda route: route.fulfill(
                status=200, body=png(*WIDE), content_type="image/png"
            ),
        )
        page.goto(address)
        page.goto(document)
        page.locator("form.figures-choice button").click()
        page.wait_for_selector(
            '.figure-frame[data-figure-state="loaded"]',
            state="attached",
            timeout=_WAIT_MS,
        )
        page.wait_for_function(
            "() => [...document.querySelectorAll('p.figure-caption')]"
            ".every(caption => caption.style.getPropertyValue("
            "'--figure-caption-width'))",
            timeout=_WAIT_MS,
        )
        captions = page.locator("p.figure-caption")
        assert captions.count() == 2
        narrow = box_of(page, '.figure-frame[data-figure-state="loaded"] img')
        assert narrow["width"] < WIDE[0] - ROUNDING
        page.set_viewport_size({"width": 1400, "height": 900})
        page.wait_for_function(
            "() => document.querySelector("
            "'.figure-frame[data-figure-state=\"loaded\"] img')"
            ".getBoundingClientRect().width >= " + str(WIDE[0] - ROUNDING),
            timeout=_WAIT_MS,
        )
        page.wait_for_timeout(200)

        # The missing figure: narrower than the floor, so the caption is
        # the floor's width, centred on the box.
        absent = box_of(page, ".figure-absent-box")
        first = captions.nth(0).bounding_box()
        assert first is not None
        assert abs(first["width"] - FLOOR_PX) <= ROUNDING
        assert abs(centre(first) - centre(absent)) <= ROUNDING

        # The loaded figure: wider than the floor, so the caption is its
        # width, centred on it.
        image = box_of(page, '.figure-frame[data-figure-state="loaded"] img')
        assert abs(image["width"] - WIDE[0]) <= ROUNDING
        second = captions.nth(1).bounding_box()
        assert second is not None
        assert abs(second["width"] - image["width"]) <= ROUNDING
        assert abs(centre(second) - centre(image)) <= ROUNDING

        for index in range(2):
            assert captions.nth(index).evaluate(
                "p => getComputedStyle(p).textAlign"
            ) in ("left", "start")

        # The words are inside the box, and there is room above each figure.
        words = box_of(page, ".figure-absent-reason")
        assert absent["x"] <= words["x"]
        assert words["x"] + words["width"] <= absent["x"] + absent["width"]
        assert absent["y"] <= words["y"]
        assert words["y"] + words["height"] <= absent["y"] + absent["height"]
        for selector in (".figure-absent", ".figure-frame"):
            above = page.locator(selector).first.evaluate(
                "element => parseFloat(getComputedStyle(element).marginTop)"
            )
            assert above >= LEAST_SPACE_ABOVE, selector

        # And narrowed again, the caption still matches the image.
        page.set_viewport_size({"width": 1000, "height": 900})
        page.wait_for_timeout(200)
        narrowed = box_of(page, '.figure-frame[data-figure-state="loaded"] img')
        assert narrowed["width"] < WIDE[0] - ROUNDING
        followed = captions.nth(1).bounding_box()
        assert followed is not None
        assert abs(followed["width"] - narrowed["width"]) <= ROUNDING
        assert abs(centre(followed) - centre(narrowed)) <= ROUNDING
        browser.close()
