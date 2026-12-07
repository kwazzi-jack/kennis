"""A figure's frame moves from loading to loaded or failed, in a browser
(Brian, 2026-12-01, #735), and a remembered decision to load a
document's figures holds on the next visit (#734).

The figures' host is answered by Playwright: the request is held, then
fulfilled, or refused; nothing reaches a real host (#665).
"""

from __future__ import annotations

import base64
import os
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
from click.testing import CliRunner

from kennis.cli.__main__ import main
from kennis.context import existing_corpus
from kennis.engine.corpus.collection import Collection
from kennis.gui.app import new_token
from kennis.render.html import IMAGE_UNLOADED
from kennis.service.app import build_service_app
from kennis.service.serve import ANY_PORT, HOST, port_of

playwright = pytest.importorskip("playwright.sync_api")

pytestmark = pytest.mark.browser

_WAIT_MS = 10_000
# A 1x1 PNG, the figure that arrives.
PIXEL = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


@pytest.fixture
def served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[str, str]]:
    """The window's address with its token, and a note with two remote
    figures: one that will arrive and one that will not."""
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    run = CliRunner()
    assert run.invoke(main, ["corpus", "init"]).exit_code == 0
    source = tmp_path / "sources" / "figures.md"
    source.parent.mkdir(parents=True)
    source.write_text(
        "# Figures\n\n![arrives](https://figures.example/arrives.png)\n\n"
        "Between.\n\n![never](https://figures.example/never.png)\n",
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


def states_of(page: playwright.Page) -> list[str]:
    return page.eval_on_selector_all(
        ".figure-frame", "frames => frames.map(frame => frame.dataset.figureState)"
    )


def test_a_frame_says_loading_then_loaded_or_failed(served: tuple[str, str]) -> None:
    address, document = served
    # Both held until the page is up and drawn, so the frames' listeners -
    # not the check for an image already complete - are what settle them.
    held: dict[str, playwright.Route] = {}

    def answer(route: playwright.Route) -> None:
        held[route.request.url.rsplit("/", 1)[-1]] = route

    with playwright.sync_playwright() as driver:
        browser = driver.chromium.launch(
            executable_path=os.environ.get("KENNIS_TEST_CHROMIUM") or None
        )
        page = browser.new_context().new_page()
        page.route("https://figures.example/**", answer)
        page.goto(address)
        page.goto(document)
        page.locator("form.figures-choice button").click()
        # Released when both routes are held, not after a time: a route
        # handler runs on this thread's dispatcher, which only a Playwright
        # call pumps, so the short wait is the pump and the count the event.
        for _ in range(_WAIT_MS // 20):
            if len(held) == 2:
                break
            page.wait_for_timeout(20)

        assert sorted(held) == ["arrives.png", "never.png"]
        assert states_of(page) == ["loading", "loading"]
        loading = page.locator(".figure-frame img").first
        assert loading.evaluate("image => getComputedStyle(image).opacity") == "0"

        held["never.png"].abort()
        page.wait_for_selector(
            '.figure-frame[data-figure-state="failed"]',
            state="attached",
            timeout=_WAIT_MS,
        )
        assert states_of(page) == ["loading", "failed"]
        failed = page.locator(
            '.figure-frame[data-figure-state="failed"] .figure-failed'
        )
        assert failed.is_visible()
        assert f"{IMAGE_UNLOADED} figures.example" in failed.inner_text()
        assert not page.locator(
            '.figure-frame[data-figure-state="failed"] img'
        ).is_visible()

        held["arrives.png"].fulfill(status=200, body=PIXEL, content_type="image/png")
        page.wait_for_selector(
            '.figure-frame[data-figure-state="loaded"]',
            state="attached",
            timeout=_WAIT_MS,
        )
        assert states_of(page) == ["loaded", "failed"]

        # The decision holds on the next visit, cached image and all.
        page.unroute("https://figures.example/**")
        page.route(
            "https://figures.example/**",
            lambda route: route.fulfill(
                status=200, body=PIXEL, content_type="image/png"
            ),
        )
        page.goto(document)
        page.wait_for_selector(
            '.figure-frame[data-figure-state="loading"]',
            state="detached",
            timeout=_WAIT_MS,
        )
        assert states_of(page) == ["loaded", "loaded"]
        browser.close()
