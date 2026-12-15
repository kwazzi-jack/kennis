"""Signs that a note read from a page is not the whole document.

Each answer is a sentence for the person who added the page, since what
they do about it differs: a cookie banner wants the page read some other
way, a figure drawn by a script is simply missing, a contents list that
names absent sections means the text stops early. The tron pack's
Confluence notes showed all three, silently, for weeks (#87).
"""

from __future__ import annotations

import re
from typing import Final

from bs4 import BeautifulSoup, Tag

from kennis.engine.corpus.pages.tidy import visible_text

# Phrases a consent banner uses and an article about cookies rarely does.
_CONSENT: Final = re.compile(
    r"accept all cookies|we use cookies|uses cookies to|cookie (?:policy|notice|"
    r"settings|preferences)|only necessary|manage cookies|reject all",
    re.IGNORECASE,
)

# The fewest entries a list of in-page links needs to be taken for a
# contents list, and the share of them missing that is worth a word: one
# renamed heading is not a page cut short.
_CONTENTS_AT_LEAST: Final = 3
_MISSING_SHARE: Final = 0.3

# A page this short, which also says it needs JavaScript or is an empty
# element a script fills, is a script's shell rather than a document.
_SHELL_TEXT_LIMIT: Final = 200
_MOUNT_POINTS: Final = ("root", "app", "__next", "__nuxt", "svelte")

_HEADING: Final = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$", re.MULTILINE)


def doubts_about(
    page: BeautifulSoup, markdown: str, *, placeholders: int
) -> tuple[str, ...]:
    """Every sign that `markdown`, read from `page`, is not the whole page.

    `placeholders` is how many script-drawn images were removed on the way,
    which only the reader that removed them knows.
    """
    found: list[str] = []
    if _CONSENT.search(markdown):
        found.append("it holds the text of the site's cookie-consent banner")
    if placeholders:
        figures = "figure was" if placeholders == 1 else "figures were"
        verb = "is" if placeholders == 1 else "are"
        found.append(
            f"{placeholders} {figures} drawn by the page's JavaScript and "
            f"{verb} not in the note"
        )
    missing = _missing_sections(page, markdown)
    if missing is not None:
        absent, total = missing
        found.append(
            f"the page's contents list names {total} sections and "
            f"{len(absent)} of {total} are not in the note: "
            + ", ".join(f"'{name}'" for name in absent)
        )
    return tuple(found)


def _missing_sections(
    page: BeautifulSoup, markdown: str
) -> tuple[list[str], int] | None:
    """The contents-list entries with no heading of that name in the note.

    A contents list is a list of links to anchors on the same page. Its
    entries are compared with the note's headings, not its text, since the
    list itself is usually in the text.
    """
    entries: list[str] = []
    for anchor in page.find_all("a", href=True):
        address = str(anchor["href"])
        if not address.startswith("#") or len(address) < 2:
            continue
        if anchor.find_parent("li") is None:
            continue
        name = " ".join(anchor.get_text(" ").split())
        readable = len(name) >= 3 and any(letter.isalpha() for letter in name)
        if readable and name not in entries:
            entries.append(name)
    if len(entries) < _CONTENTS_AT_LEAST:
        return None
    headings = {_normalised(heading) for heading in _HEADING.findall(markdown)}
    absent = [name for name in entries if _normalised(name) not in headings]
    if len(absent) < 2 or len(absent) < _MISSING_SHARE * len(entries):
        return None
    return absent, len(entries)


def _normalised(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def is_script_shell(page: BeautifulSoup) -> bool:
    """Whether the page is only a mount point for a script.

    Such a page holds nothing to convert, and storing its handful of words
    as a note would be storing nothing while saying it was stored.
    """
    if len(visible_text(page)) >= _SHELL_TEXT_LIMIT:
        return False
    says_so = any(
        "javascript" in fallback.get_text(" ").lower()
        for fallback in page.find_all("noscript")
    )
    has_script = page.find("script") is not None
    empty_mount = any(
        isinstance(mount := page.find(id=name), Tag) and not mount.get_text(strip=True)
        for name in _MOUNT_POINTS
    )
    return says_so or (has_script and empty_mount)


__all__ = ["doubts_about", "is_script_shell"]
