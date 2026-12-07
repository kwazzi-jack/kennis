"""A page limit keeps the start page and the pages nearest it.

Trial 7.1 (2026-11-28, #722): `--max-pages 15` on pydantic kept fifteen
pydantic-extra-types API pages and not the start page, because a sitemap
lists pages in whatever order its site wrote them and the limit cut that
list from the front. A crawl walks breadth first, so its order already is
nearest first; a sitemap's has to be made so.
"""

from __future__ import annotations

import httpx

from kennis.engine.docs.discover import discover_pages
from kennis.engine.docs.sites import DocsSite

ORIGIN = "https://docs.example.org"
START = f"{ORIGIN}/2.12/"
# Deepest first, and the start page last, as pydantic's sitemap had them.
LISTED = [
    f"{START}api/extra/types/colour/",
    f"{START}api/extra/types/country/",
    f"{START}api/extra/",
    f"{START}concepts/models/",
    START,
]


def sitemap_site() -> httpx.Client:
    urlset = "".join(f"<url><loc>{url}</loc></url>" for url in LISTED)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if path.endswith("sitemap.xml"):
            return httpx.Response(
                200,
                text=(
                    '<?xml version="1.0"?><urlset xmlns='
                    f'"http://www.sitemaps.org/schemas/sitemap/0.9">{urlset}</urlset>'
                ),
                headers={"content-type": "application/xml"},
            )
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def kept(max_pages: int) -> list[str]:
    found = discover_pages(
        sitemap_site(),
        DocsSite(project="example", base_url=START, discovery="sitemap"),
        delay=0,
        max_pages=max_pages,
    )
    return [page.url for page in found.pages]


def test_the_start_page_is_kept_first():
    assert kept(1) == [START]


def test_the_pages_nearest_the_start_come_next_in_the_sitemap_s_order():
    assert kept(3) == [START, f"{START}api/extra/", f"{START}concepts/models/"]


def test_with_room_for_all_every_page_is_kept():
    assert sorted(kept(100)) == sorted(LISTED)
