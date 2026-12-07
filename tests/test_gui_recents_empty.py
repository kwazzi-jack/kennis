"""An empty Recent searches page offers what to do next (Brian, 2026-12-02,
#740; sketch `2026-12-06-empty-recent-searches`).

With no searches recorded - a new install, or after Clear history - the
home page offers buttons, as an editor's empty start page does. Not for an
empty corpus, whose welcome already offers adding, and not beside results.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from bs4 import BeautifulSoup, Tag
from click.testing import CliRunner
from fastapi.testclient import TestClient

from kennis.cli.__main__ import main
from kennis.gui import words
from kennis.gui.app import build_app

TOKEN = "a-test-token"

# Written by hand, not read from `words`: a test that iterates the source
# passes when an entry is dropped from it (#373).
EXPECTED = {
    "/corpus": "Browse the corpus",
    "/add": "Add to the corpus",
    "/remember": "Write a note",
    "/palette": "Actions and places",
}
OPENS_A_DIALOG = {"/add", "/remember", "/palette"}


@pytest.fixture
def environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KENNIS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("KENNIS_LOG_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("KENNIS_CORPUS_ROOT", str(tmp_path / "corpus"))
    monkeypatch.setenv("KENNIS_EMBEDDING_BACKEND", "none")
    assert CliRunner().invoke(main, ["corpus", "init"]).exit_code == 0
    return tmp_path


@pytest.fixture
def corpus(environment: Path) -> Path:
    run = CliRunner()
    assert run.invoke(main, ["remember", "Antenna gains drift."]).exit_code == 0
    assert run.invoke(main, ["corpus", "index"]).exit_code == 0
    return environment


@pytest.fixture
def client() -> TestClient:
    client = TestClient(build_app(TOKEN), follow_redirects=False)
    client.get("/", params={"token": TOKEN})
    return client


def start(page: str) -> Tag | None:
    found = BeautifulSoup(page, "html.parser").select_one(".recents-start")
    return found if isinstance(found, Tag) else None


def offered(section: Tag) -> dict[str, str]:
    return {
        str(button["href"]): button.get_text(" ", strip=True)
        for button in section.select("a.button")
    }


def test_with_no_searches_the_page_offers_what_to_do(
    corpus: Path, client: TestClient
) -> None:
    section = start(client.get("/").text)

    assert section is not None
    assert words.RECENTS_EMPTY_HEADING in section.get_text()
    shown = offered(section)
    assert set(shown) == set(EXPECTED)
    for href, label in EXPECTED.items():
        assert label in shown[href]


def test_each_dialog_button_opens_its_dialog_and_works_without_a_script(
    corpus: Path, client: TestClient
) -> None:
    section = start(client.get("/").text)
    assert section is not None

    for button in section.select("a.button"):
        href = str(button["href"])
        if href in OPENS_A_DIALOG:
            assert button.get("hx-get") == href
            assert button.get("hx-target") == "#dialog"
        else:
            assert button.get("hx-get") is None
        # Without a script the link itself is followed.
        assert client.get(href).status_code == 200


def test_the_palette_button_says_its_key(corpus: Path, client: TestClient) -> None:
    section = start(client.get("/").text)
    assert section is not None

    assert "Ctrl K" in offered(section)["/palette"]


def test_the_start_gives_way_to_the_list_once_there_is_a_search(
    corpus: Path, client: TestClient
) -> None:
    client.get("/hits", params={"q": "gains", "scope": "notes"})

    page = client.get("/").text

    assert start(page) is None
    assert words.RECENTS_HEADING in page


def test_the_start_is_not_beside_results(corpus: Path, client: TestClient) -> None:
    assert start(client.get("/", params={"q": "gains"}).text) is None


def test_an_empty_corpus_has_its_welcome_and_not_the_start(
    environment: Path, client: TestClient
) -> None:
    page = client.get("/").text

    assert start(page) is None
    assert words.WELCOME_HEADING in page


def test_clearing_the_history_shows_the_start_in_its_place(
    corpus: Path, client: TestClient
) -> None:
    client.get("/hits", params={"q": "gains", "scope": "notes"})

    cleared = client.post("/history/clear", headers={"HX-Request": "true"})

    assert cleared.status_code == 200
    section = start(cleared.text)
    assert section is not None
    assert set(offered(section)) == set(EXPECTED)


# ---------------------------------------------------------------------------
# A typed search draws the page its reload draws (#741)
# ---------------------------------------------------------------------------


def recents_in(answer: str) -> Tag | None:
    found = BeautifulSoup(answer, "html.parser").select_one("#recents")
    return found if isinstance(found, Tag) else None


def test_a_typed_search_takes_the_recents_away_as_its_reload_does(
    corpus: Path, client: TestClient
) -> None:
    """Found by walking back, forward and reload: typing a search left the
    list under the results, and reloading the same address removed it."""
    client.get("/hits", params={"q": "drift", "scope": "notes"})

    answer = client.get(
        "/hits", params={"q": "gains", "scope": "notes"}, headers={"HX-Request": "true"}
    ).text

    section = recents_in(answer)
    assert section is not None
    assert section.get("hx-swap-oob") == "true"
    assert section.select("li") == []
    assert start(answer) is None


def test_emptying_the_box_brings_the_recents_back(
    corpus: Path, client: TestClient
) -> None:
    client.get("/hits", params={"q": "gains", "scope": "notes"})

    answer = client.get(
        "/hits", params={"q": "", "scope": "all"}, headers={"HX-Request": "true"}
    ).text

    section = recents_in(answer)
    assert section is not None
    assert "gains" in section.get_text()


def test_emptying_the_box_with_no_searches_brings_the_start_back(
    corpus: Path, client: TestClient
) -> None:
    answer = client.get(
        "/hits", params={"q": "", "scope": "all"}, headers={"HX-Request": "true"}
    ).text

    assert start(answer) is not None
