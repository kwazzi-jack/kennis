"""An empty ollama address is ollama's usual one for an index build, as it
already was for a search (#754): `kennis setup` leaves it empty when Enter
is pressed, and a build then refused with "needs the address of its
daemon" while a search worked.
"""

from __future__ import annotations

from kennis.engine.rag.binding import binding_from
from kennis.engine.rag.embedding import address_for, validate_binding
from kennis.engine.settings import ChunkingSettings, EmbeddingSettings


def configured(backend: str, base_url: str) -> EmbeddingSettings:
    return EmbeddingSettings(backend=backend, model="some-model", base_url=base_url)


def test_a_build_reaches_ollama_where_a_search_does() -> None:
    embedding = configured("ollama", "")

    model = binding_from(ChunkingSettings(), embedding).model

    assert model is not None
    assert model.host == address_for("ollama", embedding) == "http://localhost:11434"
    validate_binding(model)


def test_an_address_given_is_the_one_used() -> None:
    model = binding_from(
        ChunkingSettings(), configured("ollama", "http://localhost:11500")
    ).model

    assert model is not None and model.host == "http://localhost:11500"


def test_fastembed_and_the_hosted_service_are_given_no_address() -> None:
    for backend in ("fastembed", "openai"):
        model = binding_from(ChunkingSettings(), configured(backend, "")).model
        assert model is not None and model.host is None, backend
