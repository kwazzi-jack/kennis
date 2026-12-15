"""Web pages are read through what their platform publishes for programs,
then by extracting the article, and a note that looks incomplete says so
(GitHub #87, concern #768).

Each reader recognises its platform by the shape of the address or by
what the page says about itself, never by a host name, and records the
API or library version it used in `source.reader_version`.

Nothing here reaches a host: every client is an `httpx.MockTransport`.
The Confluence answer is a trimmed recording of the real REST v2 answer
for the SARAO MeerKAT Knowledge Base page "MeerKAT specifications" (id
277315585), fetched on 2026-12-15, and the landing page is the SARAO
repository's page for the RFI at u=0 report, as served that day.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path

import httpx
import pytest

from kennis import __version__
from kennis.engine.corpus.add import add_notes
from kennis.engine.corpus.collection import Collection
from kennis.engine.corpus.intake import USER_AGENT, convert_html, convert_url
from kennis.engine.errors import SourceUnreadable
from kennis.engine.events import Diagnostic, PageIncomplete, Recorder
from kennis.engine.history.repository import initialise_corpus

RECORDED = Path(__file__).parent / "recorded"
CONFLUENCE_PAGE = "https://skaafrica.atlassian.net/wiki/spaces/ESDKB/pages/277315585"
CONFLUENCE_API = (
    "https://skaafrica.atlassian.net/wiki/api/v2/pages/277315585"
    "?body-format=export_view"
)
LANDING = (
    "https://archive-gw-1.kat.ac.za/public/repository/10.48479/bhpj-nz95/index.html"
)
LANDING_PDF = (
    "https://archive-gw-1.kat.ac.za/public/repository/10.48479/bhpj-nz95/"
    "rfi_at_u_0_in_meerkat_observations.pdf"
)

type Answer = httpx.Response | Callable[[httpx.Request], httpx.Response]


def serving(
    answers: Mapping[str, Answer], *, asked: list[str] | None = None
) -> httpx.Client:
    """A client that answers each address in `answers` and 404s the rest.

    Keys are whole addresses, query included, so a test states exactly
    which request a reader is expected to make.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        address = str(request.url)
        if asked is not None:
            asked.append(address)
        answer = answers.get(address)
        if answer is None:
            return httpx.Response(404, text="not here")
        return answer(request) if callable(answer) else answer

    return httpx.Client(transport=httpx.MockTransport(handler))


def html(body: str) -> httpx.Response:
    return httpx.Response(
        200, text=body, headers={"content-type": "text/html; charset=utf-8"}
    )


def json_answer(document: object) -> httpx.Response:
    return httpx.Response(200, json=document)


def recorded_confluence() -> dict[str, object]:
    loaded = json.loads(
        (RECORDED / "confluence-cloud-v2-page-277315585.json").read_text(
            encoding="utf-8"
        )
    )
    assert isinstance(loaded, dict)
    return loaded


# Long enough that an article extractor treats it as the article.
PROSE = (
    "The MeerKAT array has a core-heavy configuration, with most of its "
    "dishes inside a kilometre and the rest spread out to eight. "
) * 6


# ---------------------------------------------------------------------------
# Confluence
# ---------------------------------------------------------------------------


def test_a_confluence_cloud_page_is_read_whole_through_its_api() -> None:
    asked: list[str] = []
    client = serving({CONFLUENCE_API: json_answer(recorded_confluence())}, asked=asked)

    converted = convert_url(CONFLUENCE_PAGE, client=client)

    # Every section, the last ones included: the note on tina stopped at
    # "Array layout" (#87).
    for heading in (
        "Key specifications",
        "Array layout",
        "System temperature",
        "System Equivalent Flux Density (SEFD)",
        "Primary beam characteristics",
    ):
        assert heading in converted.markdown, heading
    assert "cookies" not in converted.markdown.lower()
    assert "serverDuration" not in converted.markdown
    assert converted.suggested_title == "MeerKAT specifications"
    # The page itself, 1.9 MB of it, is never downloaded.
    assert asked == [CONFLUENCE_API]


def test_a_confluence_page_records_the_reader_and_the_api_version() -> None:
    client = serving({CONFLUENCE_API: json_answer(recorded_confluence())})

    converted = convert_url(CONFLUENCE_PAGE, client=client)

    assert converted.reader == "confluence"
    assert converted.reader_version == "rest/api/v2"
    assert converted.origin == f"url:{CONFLUENCE_PAGE}"
    assert converted.via == "html"
    assert converted.doubts == ()


def test_a_confluence_page_keeps_its_figures_at_their_attachment_addresses() -> None:
    client = serving({CONFLUENCE_API: json_answer(recorded_confluence())})

    converted = convert_url(CONFLUENCE_PAGE, client=client)

    assert (
        "](https://skaafrica.atlassian.net/wiki/download/attachments/277315585/"
        "antenna_location_core.png?api=v2)"
    ) in converted.markdown
    assert "data:image/gif" not in converted.markdown


def test_a_confluence_page_address_with_its_title_is_the_same_page() -> None:
    client = serving({CONFLUENCE_API: json_answer(recorded_confluence())})

    converted = convert_url(f"{CONFLUENCE_PAGE}/MeerKAT+specifications", client=client)

    assert "System temperature" in converted.markdown


def test_a_confluence_space_overview_is_read_as_its_home_page() -> None:
    base = "https://wiki.example.org/wiki"
    client = serving(
        {
            f"{base}/api/v2/spaces?keys=ESDKB": json_answer(
                {"results": [{"id": "41025538", "key": "ESDKB", "homepageId": "9"}]}
            ),
            f"{base}/api/v2/pages/9?body-format=export_view": json_answer(
                {
                    "id": "9",
                    "title": "Knowledge Base",
                    "version": {"number": 3},
                    "body": {
                        "export_view": {"value": f"<h1>Welcome</h1><p>{PROSE}</p>"}
                    },
                }
            ),
        }
    )

    converted = convert_url(f"{base}/spaces/ESDKB/overview", client=client)

    assert "# Welcome" in converted.markdown
    assert converted.reader == "confluence"


def test_a_confluence_index_page_lists_its_children_and_says_it_is_an_index() -> None:
    base = "https://wiki.example.org/wiki"
    client = serving(
        {
            f"{base}/api/v2/pages/336232568?body-format=export_view": json_answer(
                {
                    "id": "336232568",
                    "title": "MeerKAT known issues",
                    "version": {"number": 7},
                    "body": {"export_view": {"value": "<p>Known issues:</p>"}},
                }
            ),
            f"{base}/api/v2/pages/336232568/children": json_answer(
                {
                    "results": [
                        {"id": "1451950122", "title": "Astrometry"},
                        {"id": "1484193839", "title": "u = 0 RFI"},
                    ]
                }
            ),
        }
    )

    converted = convert_url(f"{base}/spaces/ESDKB/pages/336232568", client=client)

    assert f"[Astrometry]({base}/spaces/ESDKB/pages/1451950122)" in converted.markdown
    assert f"[u = 0 RFI]({base}/spaces/ESDKB/pages/1484193839)" in converted.markdown
    assert any("index" in doubt and "2" in doubt for doubt in converted.doubts)


def test_a_confluence_server_page_is_read_through_the_v1_api() -> None:
    site = "https://confluence.example.org/confluence"
    client = serving(
        {
            f"{site}/rest/api/content/4242?expand=body.export_view,version": (
                json_answer(
                    {
                        "id": "4242",
                        "type": "page",
                        "title": "Observing guide",
                        "version": {"number": 12},
                        "body": {
                            "export_view": {
                                "value": f"<h1>Observing</h1><p>{PROSE}</p>"
                            }
                        },
                    }
                )
            )
        }
    )

    converted = convert_url(f"{site}/pages/viewpage.action?pageId=4242", client=client)

    assert "# Observing" in converted.markdown
    assert converted.reader == "confluence"
    assert converted.reader_version == "rest/api/content (v1)"


def test_a_confluence_page_known_only_by_its_markup_is_read_through_the_api() -> None:
    site = "https://confluence.example.org"
    page = (
        "<html><head><meta name='ajs-page-id' content='77'>"
        "<meta name='ajs-context-path' content=''></head>"
        "<body><div id='header'>Log in</div><h1>Display</h1><p>Short.</p></body></html>"
    )
    client = serving(
        {
            f"{site}/display/OBS/Display": html(page),
            f"{site}/rest/api/content/77?expand=body.export_view,version": (
                json_answer(
                    {
                        "id": "77",
                        "title": "Display",
                        "version": {"number": 1},
                        "body": {"export_view": {"value": f"<p>{PROSE}</p>"}},
                    }
                )
            ),
        }
    )

    converted = convert_url(f"{site}/display/OBS/Display", client=client)

    assert "core-heavy configuration" in converted.markdown
    assert "Log in" not in converted.markdown
    assert converted.reader == "confluence"


def test_a_confluence_api_that_refuses_falls_back_to_the_page_and_says_so() -> None:
    page = (
        "<html><head><title>MeerKAT specifications</title></head><body>"
        f"<article><h1>MeerKAT specifications</h1><p>{PROSE}</p></article>"
        "</body></html>"
    )
    client = serving(
        {
            CONFLUENCE_API: httpx.Response(401, text="log in"),
            CONFLUENCE_PAGE: html(page),
        }
    )

    converted = convert_url(CONFLUENCE_PAGE, client=client)

    assert "core-heavy configuration" in converted.markdown
    assert converted.reader != "confluence"
    assert any("rest/api/v2" in doubt and "401" in doubt for doubt in converted.doubts)


# ---------------------------------------------------------------------------
# MediaWiki
# ---------------------------------------------------------------------------

WIKI_PAGE = (
    "<html><head>"
    "<meta name='generator' content='MediaWiki 1.43.0'>"
    "<link rel='EditURI' type='application/rsd+xml' "
    "href='https://wiki.example.org/w/api.php?action=rsd'>"
    '<script>RLCONF={"wgPageName":"Radio_telescope","wgTitle":"Radio telescope"};'
    "</script></head><body><div id='mw-navigation'>Main page</div>"
    "<h1>Radio telescope</h1><p>Rendered page.</p></body></html>"
)
WIKI_API = (
    "https://wiki.example.org/w/api.php?action=parse&page=Radio_telescope"
    "&prop=text%7Cdisplaytitle%7Crevid%7Cwikitext&format=json&formatversion=2"
    "&disableeditsection=1&redirects=1&disabletoc=1"
)
WIKI_TEXT = (
    "<div class='mw-parser-output'><h2 id='Resolution'>Resolution</h2>"
    "<p>A dish resolves about <span class='mwe-math-element'>"
    "<span class='mwe-math-mathml-inline mwe-math-mathml-a11y' style='display: none;'>"
    "<math alttext='{\\displaystyle \\theta \\approx \\lambda /D}'><mi>x</mi></math>"
    "</span><img src='https://wikimedia.org/api/rest_v1/media/math/render/svg/abc' "
    "class='mwe-math-fallback-image-inline' "
    "alt='{\\displaystyle \\theta \\approx \\lambda /D}'>"
    f"</span> radians. {PROSE}</p>"
    "<p>See <a href='/wiki/Interferometry'>interferometry</a>.</p></div>"
)


def test_a_mediawiki_page_is_read_through_the_parse_api_with_its_maths_as_tex() -> None:
    client = serving(
        {
            "https://wiki.example.org/wiki/Radio_telescope": html(WIKI_PAGE),
            WIKI_API: json_answer(
                {
                    "parse": {
                        "title": "Radio telescope",
                        "revid": 123,
                        "displaytitle": "Radio telescope",
                        "text": WIKI_TEXT,
                    }
                }
            ),
        }
    )

    converted = convert_url(
        "https://wiki.example.org/wiki/Radio_telescope", client=client
    )

    assert "$\\theta \\approx \\lambda /D$" in converted.markdown
    assert "Main page" not in converted.markdown
    assert "[interferometry](https://wiki.example.org/wiki/Interferometry)" in (
        converted.markdown
    )
    assert converted.reader == "mediawiki"
    assert converted.reader_version == "api.php action=parse, formatversion 2"
    assert converted.suggested_title == "Radio telescope"


# Wikipedia's native MathML, as `Angular resolution` was served on
# 2026-12-15: no alttext, no fallback image, only the MathML.
NATIVE_TEXT = (
    "<div class='mw-parser-output'><p>The Rayleigh criterion:</p>"
    "<dl><dd><math class='mwe-math-element mwe-math-element-block' "
    "xmlns='http://www.w3.org/1998/Math/MathML'><mi>x</mi></math></dd></dl>"
    "<p>where <math class='mwe-math-element mwe-math-element-inline'>"
    f"<mi>y</mi></math> is the wavelength. {PROSE}</p></div>"
)
NATIVE_SOURCE = (
    'The Rayleigh criterion:\n:<math display="block">\\theta \\approx '
    "1.22 \\frac{\\lambda}{D}</math>\nwhere <math>\\lambda</math> is the "
    "wavelength."
)


def native_wiki(text: str, wikitext: str) -> httpx.Client:
    return serving(
        {
            "https://wiki.example.org/wiki/Radio_telescope": html(WIKI_PAGE),
            WIKI_API: json_answer(
                {
                    "parse": {
                        "title": "Radio telescope",
                        "revid": 124,
                        "text": text,
                        "wikitext": wikitext,
                    }
                }
            ),
        }
    )


def test_native_mathml_is_written_as_the_tex_in_the_wikitext() -> None:
    client = native_wiki(NATIVE_TEXT, NATIVE_SOURCE)

    converted = convert_url(
        "https://wiki.example.org/wiki/Radio_telescope", client=client
    )

    assert "$$\\theta \\approx 1.22 \\frac{\\lambda}{D}$$" in converted.markdown
    assert "where $\\lambda$ is the wavelength" in converted.markdown
    assert converted.doubts == ()


def test_native_mathml_that_cannot_be_matched_to_its_tex_is_doubted() -> None:
    # A template rendered one formula, so the wikitext has one fewer.
    client = native_wiki(NATIVE_TEXT, "where <math>\\lambda</math> is...")

    converted = convert_url(
        "https://wiki.example.org/wiki/Radio_telescope", client=client
    )

    assert "\\lambda" not in converted.markdown
    assert any("2 formulas" in doubt for doubt in converted.doubts)


# ---------------------------------------------------------------------------
# Files on a forge
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("page", "raw"),
    [
        (
            "https://github.com/o/r/blob/main/docs/guide.md",
            "https://github.com/o/r/raw/main/docs/guide.md",
        ),
        (
            "https://gitlab.example.org/group/sub/r/-/blob/v1.0/docs/guide.md",
            "https://gitlab.example.org/group/sub/r/-/raw/v1.0/docs/guide.md",
        ),
        (
            "https://codeberg.org/o/r/src/branch/main/docs/guide.md",
            "https://codeberg.org/o/r/raw/branch/main/docs/guide.md",
        ),
    ],
)
def test_a_file_page_on_a_forge_is_read_as_the_raw_file(page: str, raw: str) -> None:
    client = serving(
        {
            raw: httpx.Response(
                200,
                text="# Guide\n\nThe *raw* markdown.\n",
                headers={"content-type": "text/plain; charset=utf-8"},
            )
        }
    )

    converted = convert_url(page, client=client)

    assert converted.markdown == "# Guide\n\nThe *raw* markdown.\n"
    assert converted.origin == f"url:{page}"
    assert converted.reader == "forge-file"
    assert converted.reader_version is None


def test_a_forge_shaped_address_with_no_raw_file_is_read_as_a_page() -> None:
    page = "https://example.org/o/r/blob/main/notes"
    client = serving(
        {
            page: html(
                f"<html><body><article><h1>Notes</h1><p>{PROSE}</p></article></body></html>"
            )
        }
    )

    converted = convert_url(page, client=client)

    assert "# Notes" in converted.markdown


# ---------------------------------------------------------------------------
# Landing pages
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("fake_mineru")
def test_a_landing_page_with_one_document_is_read_as_that_document() -> None:
    landing = (RECORDED / "sarao-repository-landing.html").read_text(encoding="utf-8")
    asked: list[str] = []
    client = serving(
        {
            LANDING: html(landing),
            LANDING_PDF: httpx.Response(
                200,
                content=b"%PDF-1.4 a report",
                headers={"content-type": "application/pdf"},
            ),
        },
        asked=asked,
    )

    converted = convert_url(LANDING, client=client)

    assert asked == [LANDING, LANDING_PDF]
    assert converted.via == "mineru"
    assert converted.origin == f"url:{LANDING}"
    assert converted.reader == "landing-page"


@pytest.mark.usefixtures("fake_mineru")
def test_a_landing_page_that_names_its_pdf_in_its_metadata_is_followed() -> None:
    page = (
        "<html><head><meta name='citation_pdf_url' "
        "content='https://journal.example.org/paper.pdf'></head>"
        f"<body><h1>A paper</h1><p>{PROSE}</p>"
        "<a href='/a.pdf'>a</a><a href='/b.pdf'>b</a></body></html>"
    )
    client = serving(
        {
            "https://journal.example.org/article/1": html(page),
            "https://journal.example.org/paper.pdf": httpx.Response(
                200, content=b"%PDF-1.4 x", headers={"content-type": "application/pdf"}
            ),
        }
    )

    converted = convert_url("https://journal.example.org/article/1", client=client)

    assert converted.via == "mineru"
    assert converted.reader == "landing-page"


def test_a_long_page_with_one_pdf_link_is_the_page_not_the_pdf() -> None:
    page = (
        "<html><body><article><h1>Results</h1>"
        f"<p>{PROSE * 4}</p><p>The <a href='/slides.pdf'>slides</a>.</p>"
        "</article></body></html>"
    )
    asked: list[str] = []
    client = serving({"https://blog.example.org/post": html(page)}, asked=asked)

    converted = convert_url("https://blog.example.org/post", client=client)

    assert asked == ["https://blog.example.org/post"]
    assert "# Results" in converted.markdown


# ---------------------------------------------------------------------------
# Any other page: the article, without the site around it
# ---------------------------------------------------------------------------

ARTICLE_PAGE = (
    "<html><head><title>Beams</title></head><body>"
    "<div class='consent'>We use cookies to improve your experience. "
    "<button>Accept all</button><button>Only necessary</button></div>"
    "<nav><a href='/'>Home</a> | <a href='/about'>About</a></nav>"
    "<article><h1>Primary beams</h1>"
    f"<p>{PROSE}</p>"
    "<figure><img src='/img/beam.png' alt='Primary beam'>"
    "<figcaption>Figure 1: the L-band primary beam</figcaption></figure>"
    f"<p>{PROSE}</p><p>See the <a href='/wiki/sensitivity'>sensitivity page</a>.</p>"
    "</article><footer>Copyright</footer></body></html>"
)


def test_a_page_is_read_as_its_article_without_the_site_around_it() -> None:
    client = serving({"https://site.example.org/beams": html(ARTICLE_PAGE)})

    converted = convert_url("https://site.example.org/beams", client=client)

    assert "# Primary beams" in converted.markdown
    assert "cookies" not in converted.markdown
    assert "Home" not in converted.markdown
    assert "Copyright" not in converted.markdown
    assert converted.reader == "article"
    assert converted.reader_version is not None
    assert converted.reader_version.startswith("trafilatura ")


def test_an_article_keeps_its_figures_their_captions_and_absolute_links() -> None:
    client = serving({"https://site.example.org/beams": html(ARTICLE_PAGE)})

    converted = convert_url("https://site.example.org/beams", client=client)

    assert "![Primary beam](https://site.example.org/img/beam.png)" in (
        converted.markdown
    )
    assert "Figure 1: the L-band primary beam" in converted.markdown
    assert "[sensitivity page](https://site.example.org/wiki/sensitivity)" in (
        converted.markdown
    )


def test_a_page_too_small_for_an_article_is_still_read() -> None:
    client = serving(
        {
            "https://x.example.org/y": html(
                "<html><body><h1>Tiny</h1><p>Bare.</p></body></html>"
            )
        }
    )

    converted = convert_url("https://x.example.org/y", client=client)

    assert "# Tiny" in converted.markdown
    assert "Bare." in converted.markdown


def test_a_headings_link_to_itself_is_not_part_of_its_name() -> None:
    # As Jupyter's HTML export and Sphinx write them.
    page = (
        "<html><body><article><h1>Counting photons"
        "<a class='anchor-link' href='#Counting-photons'>\u00b6</a></h1>"
        f"<p>{PROSE}</p><h2>The prior<a class='headerlink' href='#prior'>#</a></h2>"
        f"<p>{PROSE}</p></article></body></html>"
    )
    client = serving({"https://blog.example.org/photons": html(page)})

    converted = convert_url("https://blog.example.org/photons", client=client)

    assert "# Counting photons\n" in converted.markdown
    assert "## The prior\n" in converted.markdown


def test_a_heading_styled_by_hand_is_written_as_a_plain_heading() -> None:
    # Confluence's "Polarisation calibration" bolds four of its headings.
    markdown = convert_html(
        "<h2><strong>Leakage calibration</strong></h2><p>Leakage is...</p>"
    )

    assert "## Leakage calibration\n" in markdown


def test_a_whole_page_conversion_drops_the_placeholders_a_script_fills() -> None:
    markdown = convert_html(
        "<html><body><h1>Array layout</h1><p>The layout: "
        "<img src='data:image/gif;base64,"
        "R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==' alt=''></p>"
        "</body></html>"
    )

    assert "data:image/gif" not in markdown
    assert "The layout:" in markdown


def test_relative_links_in_a_whole_page_conversion_name_the_pages_own_site() -> None:
    markdown = convert_html(
        "<html><body><p><a href='/wiki/spaces/ESDKB/history/1'>history</a> "
        "<a href='other.html'>other</a> <a href='#top'>top</a> "
        "<img src='/img/a.png' alt='a'></p></body></html>",
        base_url="https://skaafrica.atlassian.net/wiki/spaces/ESDKB/pages/1",
    )

    assert "(https://skaafrica.atlassian.net/wiki/spaces/ESDKB/history/1)" in markdown
    assert "(https://skaafrica.atlassian.net/wiki/spaces/ESDKB/pages/other.html)" in (
        markdown
    )
    assert "(#top)" in markdown
    assert "(https://skaafrica.atlassian.net/img/a.png)" in markdown


# ---------------------------------------------------------------------------
# A note that looks incomplete says so
# ---------------------------------------------------------------------------

TRUNCATED_PAGE = (
    "<html><body><main>"
    "<ul class='toc'><li><a href='#key'>Key specifications</a></li>"
    "<li><a href='#layout'>Array layout</a></li>"
    "<li><a href='#sefd'>System Equivalent Flux Density</a></li>"
    "<li><a href='#tsys'>System temperature</a></li>"
    "<li><a href='#beam'>Primary beam characteristics</a></li></ul>"
    f"<h1 id='key'>Key specifications</h1><p>{PROSE}</p>"
    "<h1 id='layout'>Array layout</h1><p>The array layout is as follows.</p>"
    "<p><img src='data:image/gif;base64,"
    "R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw=='"
    " alt=''></p></main></body></html>"
)


def test_a_page_cut_short_at_a_lazy_image_is_doubted() -> None:
    client = serving({"https://kb.example.org/specs": html(TRUNCATED_PAGE)})

    converted = convert_url("https://kb.example.org/specs", client=client)

    assert "data:image/gif" not in converted.markdown
    assert any("contents" in doubt and "3 of 5" in doubt for doubt in converted.doubts)
    assert any("JavaScript" in doubt for doubt in converted.doubts)


def test_a_page_that_is_only_a_script_is_refused_with_the_reason() -> None:
    client = serving(
        {
            "https://app.example.org/doc": html(
                "<html><body><div id='root'></div>"
                "<noscript>You need to enable JavaScript to run this app.</noscript>"
                "<script src='/static/app.js'></script></body></html>"
            )
        }
    )

    with pytest.raises(SourceUnreadable, match="JavaScript"):
        convert_url("https://app.example.org/doc", client=client)


# ---------------------------------------------------------------------------
# What reaches the note
# ---------------------------------------------------------------------------


def test_a_note_records_the_reader_and_its_version(tmp_path: Path) -> None:
    root = tmp_path / "corpus"
    root.mkdir()
    initialise_corpus(root)
    collection = Collection(root=root, name="notes")
    client = serving({CONFLUENCE_API: json_answer(recorded_confluence())})

    add_notes(collection, [CONFLUENCE_PAGE], client=client)

    (document,) = collection.contents().documents
    assert document.frontmatter.source.reader == "confluence"
    assert document.frontmatter.source.reader_version == "rest/api/v2"


def test_adding_a_page_that_looks_incomplete_warns(tmp_path: Path) -> None:
    root = tmp_path / "corpus"
    root.mkdir()
    initialise_corpus(root)
    events = Recorder()
    client = serving({"https://kb.example.org/specs": html(TRUNCATED_PAGE)})

    add_notes(
        Collection(root=root, name="notes"),
        ["https://kb.example.org/specs"],
        client=client,
        events=events,
    )

    (warning,) = [
        event.detail
        for event in events.events_of_type(Diagnostic)
        if isinstance(event.detail, PageIncomplete)
    ]
    assert warning.url == "https://kb.example.org/specs"
    assert warning.doubts


def test_corpus_add_says_who_is_asking() -> None:
    assert USER_AGENT.startswith(f"kennis-corpus-add/{__version__} ")
    assert "https://github.com/kwazzi-jack/kennis" in USER_AGENT
