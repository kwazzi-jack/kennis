"""What changing a setting costs, as data (#410).

Eight costs, and a setting may carry more than one. `next_search`,
`next_add`, `next_index` and `next_cite` take effect the next time kennis
searches, adds, builds an index or cites; `next_command` at the next
command, which reads the file as it starts; `next_start` when kennis next
starts, because the log is opened once, at the start; `rebuild` leaves every
index on what it was built with until it is rebuilt, because an index
records its model and chunk size in `binding.json` and a query embedded by
another model is compared against vectors it cannot be compared against;
`leaves_machine` sends document text to a third party (rules.md 4.5).

Keyed by value as well as by key, because only the hosted backends send
anything away. The words are in `render/settings.py`, so every front end
says the same thing about the same change.
"""

from __future__ import annotations

from typing import Final, Literal

type SettingCost = Literal[
    "next_search",
    "next_add",
    "next_index",
    "next_cite",
    "next_command",
    "next_document",
    "next_start",
    "rebuild",
    "leaves_machine",
]

# The host is absent from the binding, so moving an embedding daemon
# changes no stored vector, only where the next query is embedded.
_COSTS: Final[dict[str, tuple[SettingCost, ...]]] = {
    "embedding.backend": ("rebuild",),
    "embedding.model": ("rebuild",),
    "embedding.base_url": ("next_search",),
    "embedding.api_key": ("next_search",),
    "conversion.backend": ("next_add",),
    "conversion.mode": ("next_add",),
    "conversion.api_key": ("next_add",),
    "retrieval.corpus_method": ("next_search",),
    "retrieval.default_top_k": ("next_search",),
    "retrieval.scores": ("next_search",),
    "retrieval.default_collections": ("next_search",),
    # Read at each search; performance's reading ahead, at the next start.
    "retrieval.index_memory": ("next_search",),
    "retrieval.adaptive_minutes": ("next_search",),
    "chunking.size": ("rebuild",),
    # Sends a DOI and this address to Unpaywall, not a document's text, so
    # it is not `leaves_machine`; setting it is the asking (#475).
    "literature.unpaywall_email": ("next_add",),
    # Recorded in `binding.json`: stored vectors were scaled, or not, when
    # they were built.
    "embedding.normalise": ("rebuild",),
    # How many passages go to the backend at once - a build's speed, not
    # what is built.
    "embedding.batch_size": ("next_index",),
    "embedding.timeout_seconds": ("next_search", "next_index"),
    "embedding.api_key_env": ("next_search",),
    "chunking.overlap": ("rebuild",),
    # Which legs run is read at the search; whether a bundle's index has
    # vectors for the meaning leg is decided when it is built.
    "retrieval.context_method": ("next_search", "next_index"),
    "corpus.keep_original": ("next_add",),
    "corpus.default_group": ("next_add",),
    "conversion.repair_ligatures": ("next_add",),
    "conversion.batch_size": ("next_add",),
    "conversion.quality": ("next_add",),
    "conversion.device": ("next_add",),
    "conversion.threads": ("next_add",),
    "conversion.timeout_minutes": ("next_add",),
    "literature.request_delay": ("next_add",),
    "literature.citation_style": ("next_cite",),
    # Read by each command as it starts; the window prints no hints.
    "terminal.messages": ("next_command",),
    "logging.level": ("next_start",),
    "logging.max_bytes": ("next_start",),
    "logging.backup_count": ("next_start",),
    # Read when the service starts, as the log's settings are.
    "service.idle_minutes": ("next_start",),
    # Read each time a document's page is drawn.
    "figures.trusted_hosts": ("next_document",),
}

# The values that send document text off this machine, per key.
_HOSTED: Final[dict[str, frozenset[str]]] = {
    "embedding.backend": frozenset({"openai"}),
    "conversion.backend": frozenset({"datalab"}),
}

# Every key with a cost recorded, for a caller that sets keys of both kinds.
COSTED: Final = frozenset(_COSTS)

# Settings with no cost to state, because no front end offers to change
# them where a cost would be read: `corpus.root` moves the corpus itself.
COSTLESS: Final = frozenset({"corpus.root"})


def costs_of(key: str, value: str) -> tuple[SettingCost, ...]:
    """What setting `key` to `value` costs.

    Raises `KeyError` for a key with no cost recorded, including those in
    `COSTLESS`, so a caller cannot read an empty tuple as "free".
    """
    costs = _COSTS[key]
    if value in _HOSTED.get(key, frozenset()):
        return (*costs, "leaves_machine")
    return costs


__all__ = ["COSTED", "COSTLESS", "SettingCost", "costs_of"]
