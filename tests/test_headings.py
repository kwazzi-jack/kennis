"""Headings MinerU read as letter-spaced small capitals, rejoined (#776).

A journal sets some headings in small capitals with wide letter spacing,
and its PDF draws them so: MinerU writes "DATA AVA I L A B I L I T Y", which
search cannot find as "availability". Each heading here is one the corpus
held.
"""

from __future__ import annotations

import pytest

from kennis.engine.corpus.headings import rejoin_headings

NO_VOCABULARY: frozenset[str] = frozenset()


@pytest.mark.parametrize(
    ("damaged", "rejoined"),
    [
        ("## DATA AVA I L A B I L I T Y", "## DATA AVAILABILITY"),
        (
            "## 2 OB SE RVAT IO N S A N D DATA P RO CE S S I NG",
            "## 2 OBSERVATIONS AND DATA PROCESSING",
        ),
        (
            "## 2 O B S E RVAT I O N S AND DATA REDUCTION",
            "## 2 OBSERVATIONS AND DATA REDUCTION",
        ),
        (
            "## 4 IMAGING THE FOLLOW-UP O B S E RVAT I O N S",
            "## 4 IMAGING THE FOLLOW-UP OBSERVATIONS",
        ),
        (
            "## A P P E N D I X B : A D D I T I O NA L O B S E RVAT I O N S I N COSMOS",
            "## APPENDIX B : ADDITIONAL OBSERVATIONS IN COSMOS",
        ),
        ("## a b s t r a c t", "## abstract"),
        ("## a r t i c l e i n f o", "## article info"),
    ],
)
def test_a_letter_spaced_heading_is_rejoined_in_its_own_case(
    damaged: str, rejoined: str
):
    text, count = rejoin_headings(f"{damaged}\n\nBody text.\n", NO_VOCABULARY)

    assert text == f"{rejoined}\n\nBody text.\n"
    assert count == 1


def test_a_word_of_the_document_the_word_list_lacks_is_kept_whole():
    """wordninja's English list splits a survey's name ("might ee"); the
    PDF's own words say it is one word."""
    vocabulary = frozenset({"mightee", "the", "survey"})

    text, _ = rejoin_headings("## T H E M I G H T E E S U RV E Y", vocabulary)

    assert text == "## THE MIGHTEE SURVEY"


def test_whole_words_in_a_letter_spaced_heading_are_not_re_split():
    """Only a run holding a single letter goes to the word list: these
    names, with no PDF words to keep them, would come back as "might ee"
    and "as kap"."""
    text, _ = rejoin_headings("## MIGHTEE ASKAP - A B S T R A C T", NO_VOCABULARY)

    assert text == "## MIGHTEE ASKAP - ABSTRACT"


@pytest.mark.parametrize(
    "untouched",
    [
        "## 3 RESULTS AND DISCUSSION",
        "## A B",
        "## Model of the X Y Z components",
        "Body text with a b c d e as letters in a list.",
        "## Appendix A: the X Y Z model",
    ],
)
def test_text_that_is_not_a_letter_spaced_heading_is_left_alone(untouched: str):
    """Real words in a heading are never re-split, and a paragraph's single
    letters are not a heading's."""
    text, count = rejoin_headings(untouched, NO_VOCABULARY)

    assert (text, count) == (untouched, 0)
