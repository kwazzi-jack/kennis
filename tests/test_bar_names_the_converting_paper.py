"""While a document converts, the bar names that document (concern #761).

A remote sync of the tron pack showed `fenderRadioTransientsAntediluvian2011.pdf`
for two hours while MinerU converted the next paper, a 910-page textbook.
An add converts its documents before the loop that names each one, so the
name shown during a conversion was the one the previous add left behind.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from kennis.engine.corpus.add import add_literature
from kennis.engine.corpus.collection import Collection
from kennis.engine.corpus.converters import ConversionBatch
from kennis.engine.events import ItemStarted, Recorder
from test_add_literature import FrontPageConverter, a_pdf, arxiv_client


class NamingConverter(FrontPageConverter):
    """Notes which item the events last named when each run starts."""

    def __init__(self, events: Recorder) -> None:
        super().__init__({})
        self.events = events
        self.named_at_start: list[str | None] = []

    def convert(self, paths: Sequence[Path]) -> ConversionBatch:
        started = [
            event.item for event in self.events.events if isinstance(event, ItemStarted)
        ]
        self.named_at_start.append(started[-1] if started else None)
        return super().convert(paths)


def test_a_paper_is_named_before_it_converts(tmp_path: Path) -> None:
    papers = Collection(root=tmp_path / "corpus", name="literature")
    events = Recorder()
    converter = NamingConverter(events)
    first = a_pdf(tmp_path / "first.pdf")
    second = a_pdf(tmp_path / "second.pdf", body=b"%PDF-1.7\nanother\n")

    # One add a paper, as a sync makes them.
    for path in (first, second):
        add_literature(
            papers,
            [str(path)],
            converter=converter,
            arxiv=arxiv_client(),
            events=events,
        )

    assert converter.named_at_start == [str(first), str(second)]
