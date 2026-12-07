"""The window remembers a reader's decision to load a document's figures
(Brian, 2026-12-01, #734).

Both walls follow the decision: the renderer draws the figures and the
content policy lets the browser fetch them, because each without the
other is a figure refused or never asked for. The form is the page's own
(gui rule: a form is tested by submitting the form the page drew).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from bs4 import BeautifulSoup, Tag
from click.testing import CliRunner
from fastapi.testclient import TestClient

from kennis.cli.__main__ import main
from kennis.context import existing_corpus
from kennis.engine.corpus.collection import Collection
from kennis.gui import words
from kennis.gui.app import build_app
from kennis.render.html import IMAGE_BLOCKED

TOKEN = "t" * 32
FIGURE = "https://figures.example/one.png"


@pytest.fixture
def corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    assert CliRunner().invoke(main, ["corpus", "init"]).exit_code == 0
    return tmp_path


@pytest.fixture
def client(corpus: Path) -> TestClient:
    opened = TestClient(build_app(TOKEN), follow_redirects=False)
    assert opened.get("/", params={"token": TOKEN}).status_code == 200
    return opened


@pytest.fixture
def note(corpus: Path) -> str:
    source = corpus / "sources" / "figures.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(f"# Figures\n\n![one]({FIGURE})\n\nText.\n", encoding="utf-8")
    added = CliRunner().invoke(main, ["corpus", "add", "-n", str(source)])
    assert added.exit_code == 0, added.output
    (document,) = (
        Collection(root=existing_corpus().corpus_root, name="notes")
        .contents()
        .documents
    )
    return document.id


def page_of(client: TestClient, note: str) -> tuple[BeautifulSoup, str]:
    answer = client.get(f"/document/notes/{note}")
    assert answer.status_code == 200
    return BeautifulSoup(answer.text, "html.parser"), answer.headers[
        "Content-Security-Policy"
    ]


def drawn_figures(page: BeautifulSoup) -> list[str]:
    return [str(image.get("src")) for image in page.select("article img")]


def admits_any_host(policy: str) -> bool:
    (images,) = [
        part.strip()
        for part in policy.split(";")
        if part.strip().startswith("img-src ")
    ]
    return "https:" in images.split(" ")


def submit(client: TestClient, page: BeautifulSoup, label: str) -> None:
    """Press the button with these words, sending what its form holds."""
    (button,) = [
        button for button in page.select("form button") if label in button.get_text()
    ]
    form = button.find_parent("form")
    assert isinstance(form, Tag)
    assert str(form.get("method", "")).lower() == "post"
    fields = {
        str(field.get("name")): str(field.get("value", ""))
        for field in form.select("input[name]")
    }
    if button.get("name"):
        fields[str(button.get("name"))] = str(button.get("value", ""))
    answer = client.post(str(form.get("action")), data=fields)
    assert answer.status_code == 303, answer.text


def test_figures_are_blocked_until_the_reader_loads_them(client: TestClient, note: str):
    page, policy = page_of(client, note)

    assert f"{IMAGE_BLOCKED} figures.example" in page.get_text()
    assert drawn_figures(page) == []
    assert not admits_any_host(policy)


def test_loading_them_is_remembered_for_the_next_visit(client: TestClient, note: str):
    page, _ = page_of(client, note)

    submit(client, page, words.LOAD_IMAGES)
    again, policy = page_of(client, note)

    assert drawn_figures(again) == [FIGURE]
    assert admits_any_host(policy)
    assert words.LOAD_IMAGES not in again.get_text()


def test_a_remembered_decision_can_be_taken_back(client: TestClient, note: str):
    page, _ = page_of(client, note)
    submit(client, page, words.LOAD_IMAGES)
    loaded, _ = page_of(client, note)

    submit(client, loaded, words.STOP_LOADING_IMAGES)
    again, policy = page_of(client, note)

    assert drawn_figures(again) == []
    assert not admits_any_host(policy)


def test_the_policy_admits_other_hosts_only_on_that_document(
    client: TestClient, note: str
):
    page, _ = page_of(client, note)
    submit(client, page, words.LOAD_IMAGES)

    elsewhere = client.get("/")

    assert not admits_any_host(elsewhere.headers["Content-Security-Policy"])


def test_loading_is_never_a_get(client: TestClient, note: str):
    """A GET that writes is one a prefetcher follows (root invariants)."""
    answer = client.get(f"/document/notes/{note}/figures", params={"load": "on"})
    again, _ = page_of(client, note)

    assert answer.status_code in (404, 405)
    assert drawn_figures(again) == []


def test_a_figure_arxiv_lacks_offers_nothing_to_load(client: TestClient, corpus: Path):
    """Loading would fetch arXiv's page for a figure it has no image of,
    so the page offers no control for it (#738)."""
    source = corpus / "sources" / "lacking.md"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "# Lacking\n\n![Refer to caption](https://arxiv.org/html/1812.06162)\n",
        encoding="utf-8",
    )
    added = CliRunner().invoke(main, ["corpus", "add", "-n", str(source)])
    assert added.exit_code == 0, added.output
    (document,) = (
        Collection(root=existing_corpus().corpus_root, name="notes")
        .contents()
        .documents
    )

    page, _ = page_of(client, document.id)

    assert page.select("span.figure-absent")
    assert words.LOAD_IMAGES not in page.get_text()
