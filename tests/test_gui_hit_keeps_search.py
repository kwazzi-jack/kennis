"""A document opened from a hit keeps the search it came from (#741, #755).

Brian, 2026-12-08: the hit's link carries the search's scope and mode as
well as its query, so the document page's search box, its way back to
the results and its list of matches all search the same way again.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from test_gui_document import a_note, client, corpus, found, page_of

__all__ = ["client", "corpus"]


def asked(href: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(href).query)


def test_a_hit_s_link_carries_the_scope_and_the_mode(
    corpus: Path, client: TestClient
) -> None:
    a_note(corpus)

    answer = client.get("/", params={"q": "imaging", "scope": "notes", "mode": "bm25"})
    links = BeautifulSoup(answer.text, "html.parser").select("#hits .heading a.title")

    assert links, "the fixture no longer finds a hit"
    for link in links:
        carried = asked(str(link["href"]))
        assert carried["q"] == ["imaging"]
        assert carried["scope"] == ["notes"]
        assert carried["mode"] == ["bm25"]


def test_a_search_everywhere_as_configured_carries_neither(
    corpus: Path, client: TestClient
) -> None:
    a_note(corpus)

    answer = client.get("/", params={"q": "imaging"})
    (first, *_) = BeautifulSoup(answer.text, "html.parser").select(
        "#hits .heading a.title"
    )

    carried = asked(str(first["href"]))
    assert carried["q"] == ["imaging"]
    assert "scope" not in carried and "mode" not in carried


def test_the_document_s_search_box_holds_the_scope_and_the_mode(
    corpus: Path, client: TestClient
) -> None:
    identifier = a_note(corpus)

    soup = page_of(client, identifier, q="imaging", scope="notes", mode="bm25")

    assert found(soup, "input[name=q]")["value"] == "imaging"
    assert found(soup, "select[name=scope] option[selected]")["value"] == "notes"
    assert found(soup, "select[name=mode] option[selected]")["value"] == "bm25"


def test_the_way_back_and_the_matches_search_the_same_way(
    corpus: Path, client: TestClient
) -> None:
    identifier = a_note(corpus)

    soup = page_of(client, identifier, q="imaging", scope="notes", mode="bm25")
    back = found(soup, ".doc-bar .crumbs a")
    matches = soup.select(".inspector .matches a")

    assert matches, "the fixture no longer lists a match"
    for href in [str(back["href"]), *(str(link["href"]) for link in matches)]:
        carried = asked(href)
        assert carried["q"] == ["imaging"], href
        assert carried["scope"] == ["notes"], href
        assert carried["mode"] == ["bm25"], href


def test_a_scope_or_mode_the_window_does_not_offer_is_ignored(
    corpus: Path, client: TestClient
) -> None:
    identifier = a_note(corpus)

    soup = page_of(client, identifier, q="imaging", scope="nowhere", mode="magic")

    assert found(soup, "select[name=scope] option[selected]")["value"] == "all"
    assert found(soup, "select[name=mode] option[selected]")["value"] == ""
