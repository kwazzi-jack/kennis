"""Hugging Face refusing MinerU's model download (concern #760).

A remote machine's `.bashrc` exported an `HF_TOKEN` Hugging Face no longer
accepted. huggingface_hub sends the token it finds even to a public
repository, and MinerU's three are public, so every model download came
back 401. kennis reported it 54 times, once a paper, as `mineru failed:
Failed to parse <pdf>: 401 Client Error`, which blames the document.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from kennis.engine.corpus.converters import MineruConverter
from kennis.engine.corpus.sync import sync_corpus
from kennis.engine.errors import ConverterRefused
from kennis.engine.history.repository import initialise_corpus
from kennis.engine.pack.store import install_pack
from kennis.engine.pack.update import update_pack


def a_pdf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.7\nnot really a pdf\n")
    return path


def runs(log: Path) -> list[str]:
    """The `HF_HUB_DISABLE_IMPLICIT_TOKEN` each fake run saw, in order."""
    return [
        line.removeprefix("hf-implicit-token-off=")
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.startswith("hf-implicit-token-off=")
    ]


def test_a_refused_token_is_dropped_and_the_run_repeated(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The repositories are public: without the token the download works."""
    monkeypatch.setenv("MINERU_FAKE_REFUSE_TOKEN", "implicit")

    batch = MineruConverter().convert([a_pdf(tmp_path / "paper.pdf")])

    assert list(batch.markdown) == [tmp_path / "paper.pdf"]
    assert runs(fake_mineru) == ["unset", "1"]


def test_a_run_that_was_not_refused_is_not_repeated(
    fake_mineru: Path, tmp_path: Path
) -> None:
    """The control: the token is the reader's and is sent unless refused."""
    MineruConverter().convert([a_pdf(tmp_path / "paper.pdf")])

    assert runs(fake_mineru) == ["unset"]


def test_a_document_s_own_failure_is_not_repeated(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINERU_FAKE_SKIP", "doomed")
    monkeypatch.setenv("MINERU_FAKE_EXIT", "1")

    with pytest.raises(Exception, match="mineru failed"):
        MineruConverter().convert([a_pdf(tmp_path / "doomed.pdf")])

    assert runs(fake_mineru) == ["unset"]


def test_a_download_refused_without_the_token_too_names_hugging_face(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refused either way: the converter's fault, said as such, and not
    filed against the document."""
    monkeypatch.setenv("MINERU_FAKE_REFUSE_TOKEN", "always")

    with pytest.raises(ConverterRefused) as raised:
        MineruConverter().convert([a_pdf(tmp_path / "paper.pdf")])

    said = str(raised.value)
    assert "Hugging Face" in said
    assert "model" in said
    assert "Failed to parse" not in said
    assert runs(fake_mineru) == ["unset", "1"]


HEADER = (
    'kennis:\n  schema_version: 1\npack:\n  id: alpha\n  name: n\n  version: "1.0.0"\n'
)


def a_paper(number: int) -> str:
    return (
        f"    - citekey: paper{number}\n"
        f'      title: "Paper {number}"\n'
        '      authors: ["Author, A."]\n'
        "      year: 2020\n"
        f'      identifier: "10.1000/paper.{number}"\n'
        f"      file: papers/paper{number}.pdf\n"
    )


def test_a_sync_stops_converting_after_one_refusal(
    fake_mineru: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One refusal, said once; the other papers wait for the next sync
    rather than each being refused in turn."""
    monkeypatch.setenv("MINERU_FAKE_REFUSE_TOKEN", "always")
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    initialise_corpus(corpus)
    pack = tmp_path / "pack"
    for number in (1, 2, 3):
        a_pdf(pack / "papers" / f"paper{number}.pdf")
    declaration = pack / "alpha.ken.yml"
    declaration.write_text(
        HEADER
        + "corpus:\n  literature:\n"
        + "".join(a_paper(number) for number in (1, 2, 3)),
        encoding="utf-8",
    )
    update_pack(declaration)
    install_pack(corpus, declaration)
    nothing = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(404)))

    report = sync_corpus(corpus, arxiv=nothing, client=nothing, request_delay_seconds=0)

    assert len(report.failed) == 3
    reasons = dict(report.why)
    assert len(reasons) == 1
    [reason] = reasons.values()
    assert "Hugging Face" in str(reason)
    # Two runs for the first paper - with the token, then without - and
    # none for the others.
    assert runs(fake_mineru) == ["unset", "1"]
