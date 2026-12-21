"""Headings MinerU read as letter-spaced small capitals, rejoined (#776).

A journal sets some headings in small capitals with wide letter spacing,
and its PDF draws them so: the text layer itself holds "DATA AVA I L A B I L
I T Y", and so does MinerU's markdown, where search cannot find it as
"availability". 10 of 54 papers in one corpus held such a heading.

**wordninja splits; this module only chooses what it is given.** A run of
purely alphabetic tokens is joined and wordninja, which finds the likeliest
words by their frequency in English, gives the pieces. Their lengths are
cut from the original characters, so the heading keeps its case. A token
with a digit, a hyphen or a colon ends a run and is kept as it was
("FOLLOW-UP", "B :").

**Only what is plainly letter-spaced.** A heading qualifies when it has a
run of at least four single-letter tokens: the corpus's shortest was
"O B S E", and "the X Y Z model" has three. Within a qualifying heading only
a run holding a single letter is re-split, so its ordinary words are left.

**The document's words over the word list's.** wordninja's list is general
English and splits a name it lacks ("might ee" for MIGHTEE, "as kap" for
ASKAP). Two adjacent pieces are joined again when the join is a word of the
PDF's own text layer and one of the pieces is not.
"""

from __future__ import annotations

import re
from typing import Final

_HEADING: Final = re.compile(r"^(#{1,6} )(.*)$", re.MULTILINE)
_SINGLE_LETTERS: Final = re.compile(r"(?:^|\s)(?:[^\W\d_]\s+){3}[^\W\d_](?=\s|$)")
_ALPHABETIC: Final = re.compile(r"[^\W\d_]+")


def rejoin_headings(markdown: str, vocabulary: frozenset[str]) -> tuple[str, int]:
    """`markdown` with each letter-spaced heading rejoined, and how many
    headings changed. `vocabulary` is the PDF's own words, lower-cased, and
    may be empty, which leaves wordninja's pieces as they are."""
    rejoined = 0

    def heading_rejoined(match: re.Match[str]) -> str:
        nonlocal rejoined
        title = match.group(2)
        if not _SINGLE_LETTERS.search(title):
            return match.group()
        repaired = _rejoined_title(title, vocabulary)
        if repaired != title:
            rejoined += 1
        return match.group(1) + repaired

    return _HEADING.sub(heading_rejoined, markdown), rejoined


def _rejoined_title(title: str, vocabulary: frozenset[str]) -> str:
    tokens = title.split()
    words: list[str] = []
    run: list[str] = []
    for token in [*tokens, ""]:
        if token and _ALPHABETIC.fullmatch(token):
            run.append(token)
            continue
        words.extend(_resplit(run, vocabulary))
        run = []
        if token:
            words.append(token)
    return " ".join(words)


def _resplit(run: list[str], vocabulary: frozenset[str]) -> list[str]:
    """The run's letters split into words, or the run as it was when no
    token of it is a single letter."""
    if not any(len(token) == 1 for token in run):
        return run
    # Imported here: its 0.5 MB word list is read at import, and only a
    # paper with a letter-spaced heading needs it.
    import wordninja

    letters = "".join(run)
    pieces: list[str] = []
    position = 0
    for piece in wordninja.split(letters):
        pieces.append(letters[position : position + len(piece)])
        position += len(piece)
    return _joined_where_the_document_says(pieces, vocabulary)


def _joined_where_the_document_says(
    pieces: list[str], vocabulary: frozenset[str]
) -> list[str]:
    joined: list[str] = []
    for piece in pieces:
        if joined:
            together = (joined[-1] + piece).lower()
            either_unknown = (
                joined[-1].lower() not in vocabulary or piece.lower() not in vocabulary
            )
            if together in vocabulary and either_unknown:
                joined[-1] += piece
                continue
        joined.append(piece)
    return joined
