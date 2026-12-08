"""A query is embedded with the prompt its model was trained on (#753).

Qwen3-Embedding reads a query as `Instruct: <task>\\nQuery:<query>` and a
document as plain text. Every place a query is embedded - a search's
meaning leg and the anchors that place its scores - sends the prompt, and
an index build never does, so no stored vector changes.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from kennis.engine.corpus.add import AddOptions, add_notes
from kennis.engine.corpus.collection import Collection
from kennis.engine.rag import anchors
from kennis.engine.rag.anchors import ANCHOR_QUESTIONS, unrelated_reference
from kennis.engine.rag.binding import Binding
from kennis.engine.rag.chunking import ChunkParameters
from kennis.engine.rag.embedding import ModelBinding, embed_texts
from kennis.engine.rag.index import LoadedIndex, build_index, load_index
from kennis.engine.rag.loaders import CollectionLoader
from kennis.engine.rag.prompts import query_prompt
from kennis.engine.rag.search import search

QWEN = "Qwen/Qwen3-Embedding-0.6B"


class RecordingEmbedder:
    """Keeps every text it was sent, in order."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def embed(self, texts: list[str]) -> np.ndarray:
        self.sent.extend(texts)
        return np.ones((len(texts), 4), dtype=np.float32)


@pytest.fixture(autouse=True)
def nothing_cached() -> None:
    anchors.forget_anchor_vectors()


@pytest.mark.parametrize(
    "model",
    [QWEN, "Qwen/Qwen3-Embedding-0.6B-Q", "qwen3-embedding:0.6b", "Qwen3-Embedding-8B"],
)
def test_every_spelling_of_qwen3_embedding_has_a_query_prompt(model: str) -> None:
    prompt = query_prompt(model)

    assert prompt is not None
    assert prompt.startswith("Instruct: ")
    assert prompt.endswith("\nQuery:")


@pytest.mark.parametrize(
    "model", ["BAAI/bge-small-en-v1.5", "text-embedding-3-large", "test"]
)
def test_a_model_without_one_has_none(model: str) -> None:
    assert query_prompt(model) is None


def test_a_query_is_prompted_and_a_document_is_not() -> None:
    binding = ModelBinding(kind="fastembed", model=QWEN)
    embedder = RecordingEmbedder()

    embed_texts(binding, ["gain solutions"], embedder=embedder, role="query")
    embed_texts(binding, ["gain solutions"], embedder=embedder, role="document")

    prompt = query_prompt(QWEN)
    assert embedder.sent == [f"{prompt}gain solutions", "gain solutions"]


def test_a_query_for_a_model_without_a_prompt_is_sent_as_typed() -> None:
    embedder = RecordingEmbedder()

    embed_texts(
        ModelBinding(kind="fastembed", model="BAAI/bge-small-en-v1.5"),
        ["gain solutions"],
        embedder=embedder,
        role="query",
    )

    assert embedder.sent == ["gain solutions"]


def indexed_with(
    model: str, tmp_path: Path, embedder: RecordingEmbedder
) -> LoadedIndex:
    notes = Collection(root=tmp_path / "corpus", name="notes")
    source = tmp_path / "sources" / "cal.md"
    source.parent.mkdir(parents=True)
    source.write_text("# Calibration\n\nSolving for antenna gains.\n", encoding="utf-8")
    add_notes(notes, [str(source)], AddOptions())
    build_index(
        CollectionLoader(notes),
        index_root=tmp_path / "index",
        binding=Binding(
            chunking=ChunkParameters(),
            model=ModelBinding(kind="fastembed", model=model),
        ),
        embedder=embedder,
    )
    return load_index(tmp_path / "index", "notes")


def test_a_search_prompts_its_query_and_the_build_left_chunks_plain(
    tmp_path: Path,
) -> None:
    embedder = RecordingEmbedder()
    index = indexed_with(QWEN, tmp_path, embedder)
    built = list(embedder.sent)

    search(index, "antenna gains", embedder=embedder)

    prompt = query_prompt(QWEN)
    assert built and not any(text.startswith("Instruct:") for text in built)
    assert embedder.sent[len(built) :] == [f"{prompt}antenna gains"]


def test_the_anchors_are_prompted_as_queries(tmp_path: Path) -> None:
    embedder = RecordingEmbedder()
    index = indexed_with(QWEN, tmp_path, embedder)
    built = len(embedder.sent)

    unrelated_reference(index, host=None, embedder=embedder)

    prompt = query_prompt(QWEN)
    assert embedder.sent[built:] == [f"{prompt}{text}" for text in ANCHOR_QUESTIONS]
