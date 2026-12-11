"""A docs project's own sitemap, below its site's root (concern #759).

vast-pipeline is served at `https://vast-survey.org/vast-pipeline/1.2.0/`.
Its site's robots.txt names only the site's own sitemap, which lists none
of the pipeline's pages, while MkDocs wrote one for the project at
`<base_url>sitemap.xml`. kennis read only the first, and the sync said
"sitemap discovery found nothing" for a project with 88 pages.
"""

from __future__ import annotations

import httpx

from kennis.engine.docs.discover import discover_pages, discovery_mode
from kennis.engine.docs.sites import DocsSite

BASE = "https://survey.example/pipeline/1.2.0/"


def a_sitemap(*urls: str) -> str:
    entries = "".join(f"<url><loc>{url}</loc></url>" for url in urls)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</urlset>'
    )


def serving_exactly(routes: dict[str, httpx.Response]) -> httpx.Client:
    """A client answering each URL exactly: the site's sitemap and the
    project's share a file name, so a substring match cannot tell them
    apart."""

    def handler(request: httpx.Request) -> httpx.Response:
        return routes.get(str(request.url), httpx.Response(404))

    return httpx.Client(transport=httpx.MockTransport(handler))


def a_site() -> DocsSite:
    return DocsSite(project="pipeline", base_url=BASE)


SITE_SITEMAP = a_sitemap("https://survey.example/", "https://survey.example/news/")
PROJECT_SITEMAP = a_sitemap(BASE, BASE + "guide/start/", BASE + "reference/api/")


def test_the_project_sitemap_is_read_when_robots_names_only_the_sites() -> None:
    client = serving_exactly(
        {
            "https://survey.example/robots.txt": httpx.Response(
                200,
                text="User-agent: *\nAllow: /\n"
                "Sitemap: https://survey.example/sitemap.xml\n",
            ),
            "https://survey.example/sitemap.xml": httpx.Response(
                200, text=SITE_SITEMAP
            ),
            BASE + "sitemap.xml": httpx.Response(200, text=PROJECT_SITEMAP),
        }
    )

    found = discover_pages(client, a_site())

    assert found.mode == "sitemap"
    assert [page.key for page in found.pages] == [
        "pipeline/1.2.0",
        "pipeline/1.2.0/guide/start",
        "pipeline/1.2.0/reference/api",
    ]


def test_a_project_sitemap_alone_makes_the_site_a_sitemap_site() -> None:
    """No `Sitemap:` line and nothing at the site's root: the project's own
    file is still a sitemap, so discovery does not fall to a crawl."""
    client = serving_exactly(
        {
            "https://survey.example/robots.txt": httpx.Response(
                200, text="User-agent: *\nAllow: /\n"
            ),
            BASE + "sitemap.xml": httpx.Response(200, text=PROJECT_SITEMAP),
        }
    )

    assert discovery_mode(client, BASE) == "sitemap"
