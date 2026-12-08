"""The prompt a model was trained to read in front of a query (#753).

Some embedding models are trained on a query and a document written
differently, and read a query given as plain text as something else.
Only models whose documents take no prompt are here: a document prompt
changes every stored vector, and the embedding cache is keyed by a
chunk's digest and the chunking, not by a prompt, so adding one would
mix vectors made with and without it.

Matched on the family's name, case folded, so the spellings fastembed,
ollama and an OpenAI-compatible server use all match. The task sentence
names no subject: kennis knows nothing about what its corpus holds.
"""

from __future__ import annotations

from typing import Final

# Qwen3-Embedding's model card: `Instruct: {task}\nQuery:{query}`, with no
# space after the colon, and documents as they are.
_QWEN3_QUERY: Final = (
    "Instruct: Given a search query, retrieve relevant passages that answer "
    "the query\nQuery:"
)

_QUERY_PROMPTS: Final[tuple[tuple[str, str], ...]] = (
    ("qwen3-embedding", _QWEN3_QUERY),
)


def query_prompt(model: str) -> str | None:
    """What goes in front of a query for `model`, or None for nothing."""
    folded = model.casefold()
    for family, prompt in _QUERY_PROMPTS:
        if family in folded:
            return prompt
    return None


__all__ = ["query_prompt"]
