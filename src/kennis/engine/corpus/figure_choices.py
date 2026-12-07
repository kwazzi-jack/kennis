"""A reader's decision to load a document's figures from other sites (#734).

Figures from other hosts are not loaded unasked, because asking a host
for a paper's figures tells it which paper is being read (rules.md 4.5).
A reader who loads them for one document has decided for that document
as it then was, so the decision is kept with what identifies that state:
the last commit that touched the document's files, and the sha256 of its
markdown. **One rule forgets it for every later state**: a removal, a
change and an add back are each a commit touching those files, and the
digest covers a hand edit not yet committed (Brian, 2026-12-01).

Kept in `.git/kennis-figures.json`, inside `.git` so no commit stages it:
it is the reader's choice about this machine's requests, not a fact about
the document. The service is one process, so one lock orders the
read-modify-write of two pages choosing at once.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from kennis.engine.atomic import replace_file
from kennis.engine.corpus.collection import Collection
from kennis.engine.corpus.intake import sha256_of
from kennis.engine.corpus.layout import relative_to_corpus
from kennis.engine.errors import DocumentNotFound
from kennis.engine.history.repository import Repository

_FILENAME: Final = "kennis-figures.json"
_LOCK: Final = threading.Lock()

type Choices = dict[str, dict[str, str]]


@dataclass(frozen=True, slots=True)
class _State:
    """What a decision is kept with: the document as the reader saw it."""

    commit: str
    digest: str

    def as_entry(self) -> dict[str, str]:
        return {"commit": self.commit, "digest": self.digest}


def remember_loading_figures(
    corpus_root: Path, collection: str, document_id: str
) -> None:
    """Load this document's figures from now on, until it changes."""
    state = _state_of(corpus_root, collection, document_id)
    if state is None:
        raise DocumentNotFound(f"no document '{document_id}' in {collection}")
    with _LOCK:
        choices = _read(corpus_root)
        choices[_key(collection, document_id)] = state.as_entry()
        _write(corpus_root, choices)


def forget_loading_figures(
    corpus_root: Path, collection: str, document_id: str
) -> None:
    """Ask again before loading this document's figures."""
    with _LOCK:
        choices = _read(corpus_root)
        if choices.pop(_key(collection, document_id), None) is not None:
            _write(corpus_root, choices)


def loads_figures(corpus_root: Path, collection: str, document_id: str) -> bool:
    """Whether the reader chose to load this document's figures, as it is."""
    entry = _read(corpus_root).get(_key(collection, document_id))
    if entry is None:
        return False
    state = _state_of(corpus_root, collection, document_id)
    return state is not None and state.as_entry() == entry


def _state_of(corpus_root: Path, collection: str, document_id: str) -> _State | None:
    """The document's last commit and digest, or None when it is not held
    or was never committed."""
    try:
        document = Collection(root=corpus_root, name=collection).resolve(document_id)
    except DocumentNotFound:
        return None
    # The wrapper directory holds the figures beside the markdown, and a
    # commit touching either is a change to the document.
    anchor = document.wrapper_dir or document.md_path
    commit = Repository(corpus_root).last_change(
        relative_to_corpus(anchor, corpus_root)
    )
    if commit is None:
        return None
    return _State(commit=commit, digest=sha256_of(document.md_path.read_bytes()))


def _key(collection: str, document_id: str) -> str:
    return f"{collection}/{document_id}"


def _path(corpus_root: Path) -> Path:
    return corpus_root / ".git" / _FILENAME


def _read(corpus_root: Path) -> Choices:
    """The decisions kept; none for a missing or unreadable file, which
    costs the reader one more question and nothing else."""
    try:
        loaded = json.loads(_path(corpus_root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(loaded, dict):
        return {}
    return {
        str(key): {str(name): str(value) for name, value in entry.items()}
        for key, entry in loaded.items()
        if isinstance(entry, dict)
    }


def _write(corpus_root: Path, choices: Choices) -> None:
    replace_file(
        _path(corpus_root), json.dumps(choices, indent=1, sort_keys=True) + "\n"
    )


__all__ = ["forget_loading_figures", "loads_figures", "remember_loading_figures"]
