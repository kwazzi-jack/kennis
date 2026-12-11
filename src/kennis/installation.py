"""Where this kennis was installed from, for `kennis --version`.

A development build installed from a git tag carries the version of the
release it follows, so the version alone did not tell it from the release
(Brian, 2026-12-11). The installer records the source of a distribution
installed from anything but an index in its `direct_url.json` (PEP 610):
a version-control address with the revision asked for and the commit it
resolved to, a folder, or an archive. A release from PyPI has none.
"""

from __future__ import annotations

import json
from importlib.metadata import PackageNotFoundError, distribution
from urllib.parse import unquote, urlsplit

# A commit is named by its first seven characters, as git abbreviates it.
_COMMIT_LENGTH = 7


def source() -> str | None:
    """This installation's source, or None for one from an index."""
    try:
        record = distribution("kennis").read_text("direct_url.json")
    except PackageNotFoundError:
        return None
    return source_of(record)


def source_of(record: str | None) -> str | None:
    """The source a `direct_url.json` records, in a few words."""
    if record is None:
        return None
    try:
        given = json.loads(record)
    except json.JSONDecodeError:
        return None
    if not isinstance(given, dict):
        return None
    url = str(given.get("url", ""))
    vcs = given.get("vcs_info")
    if isinstance(vcs, dict):
        kind = str(vcs.get("vcs", "vcs"))
        revision = vcs.get("requested_revision")
        named = f"{kind} {revision}" if revision else kind
        commit = str(vcs.get("commit_id", ""))[:_COMMIT_LENGTH]
        return f"{named}, commit {commit}" if commit else named
    folder = given.get("dir_info")
    if isinstance(folder, dict):
        path = unquote(urlsplit(url).path) if url.startswith("file:") else url
        return f"editable, from {path}" if folder.get("editable") else f"from {path}"
    if "archive_info" in given:
        return f"from {url}"
    return None


__all__ = ["source", "source_of"]
