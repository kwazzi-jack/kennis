"""An embedding server that does not answer is given up on, and the
failure says what happened rather than guessing at the model name (#767).

Seen on 2026-12-12: an ollama whose model runner could not start accepted
every `/api/embed` and never answered; kennis waited 26 minutes, then said
"check that embedding.model is a model ollama serves" - which it was.

Each server here is a socket on 127.0.0.1 that misbehaves in one way, so
the real ollama client and httpx meet the failure as they would in use.
"""

from __future__ import annotations

import socket
import struct
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from kennis.engine.errors import EmbeddingUnavailable
from kennis.engine.rag.embedding import ModelBinding, embed_texts
from kennis.engine.settings import load_settings


@contextmanager
def server(behaviour: str) -> Iterator[str]:
    """A local server that, for every connection, never answers (`silent`),
    reads the whole request and closes cleanly (`hangs-up`), or resets the
    connection (`resets`)."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    listener.settimeout(0.2)
    stopping = threading.Event()
    held: list[socket.socket] = []

    def serve() -> None:
        while not stopping.is_set():
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            if behaviour == "silent":
                held.append(connection)
            else:
                # Read until the client has sent everything, so it is
                # waiting for an answer when the connection ends: closing
                # earlier lets it see the end before it has finished
                # writing, which it reports differently.
                connection.settimeout(0.3)
                try:
                    while connection.recv(65536):
                        pass
                except TimeoutError:
                    pass
                if behaviour == "resets":
                    # A zero linger makes close send a reset, not a clean end.
                    connection.setsockopt(
                        socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                    )
                else:
                    connection.shutdown(socket.SHUT_RDWR)
                connection.close()

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        stopping.set()
        worker.join()
        for connection in held:
            connection.close()
        listener.close()


def nothing_listening() -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return f"http://127.0.0.1:{port}"


def embedding_at(host: str) -> EmbeddingUnavailable:
    binding = ModelBinding(kind="ollama", model="nomic-embed-text", host=host)
    from kennis.engine.rag.embedding import _OllamaEmbedder

    with pytest.raises(EmbeddingUnavailable) as raised:
        embed_texts(
            binding, ["a passage"], embedder=_OllamaEmbedder(binding), role="document"
        )
    return raised.value


@pytest.fixture
def one_second(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KENNIS_EMBEDDING_TIMEOUT_SECONDS", "1")


def test_the_time_limit_is_a_setting_with_a_generous_default() -> None:
    # A first request loads the model, which takes a large one a minute or
    # more; the limit is for a server that will never answer.
    assert load_settings().embedding.timeout_seconds == 300


@pytest.mark.usefixtures("one_second")
def test_a_server_that_accepts_and_never_answers_is_given_up_on() -> None:
    with server("silent") as host:
        started = time.monotonic()
        failure = embedding_at(host)
        waited = time.monotonic() - started

    assert waited < 10
    said = str(failure)
    assert host in said
    assert "did not answer within 1 s" in said
    assert "embedding.timeout_seconds" in said
    assert "is a model ollama serves" not in said, "the model is not in doubt"
    assert failure.resolution != "ollama list"


@pytest.mark.usefixtures("one_second")
@pytest.mark.parametrize("behaviour", ["hangs-up", "resets"])
def test_a_server_that_hangs_up_says_so(behaviour: str) -> None:
    with server(behaviour) as host:
        failure = embedding_at(host)

    said = str(failure)
    assert host in said
    assert "closed the connection without answering" in said
    assert "is a model ollama serves" not in said
    assert failure.resolution != "ollama list"


def test_nothing_listening_says_nothing_answered() -> None:
    host = nothing_listening()

    failure = embedding_at(host)

    said = str(failure)
    assert host in said
    assert "nothing answered" in said
    assert "embedding.base_url" in said
    assert "is a model ollama serves" not in said
    assert failure.resolution != "ollama list"


def test_an_openai_compatible_server_gets_the_same_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KENNIS_EMBEDDING_TIMEOUT_SECONDS", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-real-key")
    from kennis.engine.rag.embedding import _OpenAiEmbedder

    with server("silent") as host:
        binding = ModelBinding(kind="openai", model="an-embedder", host=f"{host}/v1")
        started = time.monotonic()
        with pytest.raises(EmbeddingUnavailable) as raised:
            embed_texts(
                binding,
                ["a passage"],
                embedder=_OpenAiEmbedder(binding),
                role="document",
            )
        waited = time.monotonic() - started

    # The OpenAI client retries twice by default; each try gets the limit.
    assert waited < 15
    assert "did not answer within 1 s" in str(raised.value)
