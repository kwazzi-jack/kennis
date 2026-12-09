"""A sync's headline counts the declarations it could not fetch.

Brian, 2026-12-09 (#756): a first sync whose only paper could not be
fetched said "Synchronised nothing declared by any installed pack", which
reads as if the pack declared nothing. The headline now counts what was
not fetched, in the word the warning beneath it uses, so the two agree.
The expected lines are written by hand (#373).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from kennis.cli.__main__ import main
from kennis.client import api
from kennis.client.api import Written
from kennis.engine.corpus.sync import CorpusSync
from kennis.engine.pack.resolve import Action
from kennis.engine.refusals import NoPublisherText
from kennis.gui.pages import shown_corpus_sync
from kennis.render.packs import describe_sync

DOI = "10.48479/bhpj-nz95"
KEPT = Action(address="c.md", verdict="keep", declaration=None, existing=None)


def a_sync(*, kept: bool, not_fetched: bool) -> CorpusSync:
    failed = (f"doi:{DOI}",) if not_fetched else ()
    return CorpusSync(
        actions=(KEPT,) if kept else (),
        counts={"keep": 1} if kept else {},
        deferred=(),
        copied=(),
        failed=failed,
        why=tuple(
            (address, NoPublisherText(kind="doi", value=DOI)) for address in failed
        ),
    )


@pytest.mark.parametrize(
    ("kept", "not_fetched", "headline"),
    [
        (False, False, "nothing declared by any installed pack"),
        (False, True, "nothing, 1 declaration not fetched"),
        (True, False, "1 document unchanged"),
        (True, True, "1 document unchanged, 1 declaration not fetched"),
    ],
)
def test_the_headline_counts_what_was_not_fetched(
    kept: bool, not_fetched: bool, headline: str
):
    result = a_sync(kept=kept, not_fetched=not_fetched)

    said = describe_sync(result.counts, noun="document", not_fetched=len(result.failed))

    assert said == headline


def test_two_not_fetched_are_counted_in_the_plural():
    assert (
        describe_sync({}, noun="document", not_fetched=2)
        == "nothing, 2 declarations not fetched"
    )


def test_the_command_line_s_headline_counts_what_was_not_fetched(
    monkeypatch: pytest.MonkeyPatch,
):
    assert CliRunner().invoke(main, ["corpus", "init"]).exit_code == 0
    result = a_sync(kept=False, not_fetched=True)

    def synced(root: Path, **kwargs: object) -> Written[CorpusSync]:
        return Written(result=result, restored=[])

    monkeypatch.setattr(api, "sync_corpus", synced)

    output = CliRunner().invoke(main, ["corpus", "sync"]).output

    said = " ".join(output.split())
    assert "Synchronised nothing, 1 declaration not fetched" in said
    assert "nothing declared by any installed pack" not in said


def test_the_window_s_headline_counts_what_was_not_fetched():
    shown = shown_corpus_sync(a_sync(kept=False, not_fetched=True))

    assert shown.headline == "Nothing, 1 declaration not fetched"
