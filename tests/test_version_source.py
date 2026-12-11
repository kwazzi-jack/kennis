"""`kennis --version` says where kennis was installed from.

Brian, 2026-12-11: a dev build installed from a git tag reported
`kennis, version 0.15.0`, the same as the release, so nothing told the two
apart. The installer records where a distribution came from in its
`direct_url.json` (PEP 610) - a git address with the tag asked for and
the commit, a folder, an archive - and records nothing for one from an
index such as PyPI.
"""

from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

from kennis import installation
from kennis.cli.__main__ import main


def test_a_git_install_names_its_tag_and_commit() -> None:
    record = {
        "url": "https://github.com/kwazzi-jack/kennis",
        "vcs_info": {
            "vcs": "git",
            "requested_revision": "dev-0.15.1-2026-12-11b",
            "commit_id": "7f9ab8d33f3c042e5d96ec6fe7b85d535717b03d",
        },
    }

    assert installation.source_of(json.dumps(record)) == (
        "git dev-0.15.1-2026-12-11b, commit 7f9ab8d"
    )


def test_a_git_install_with_no_revision_asked_names_the_commit() -> None:
    record = {
        "url": "https://github.com/kwazzi-jack/kennis",
        "vcs_info": {"vcs": "git", "commit_id": "7f9ab8d33f3c"},
    }

    assert installation.source_of(json.dumps(record)) == "git, commit 7f9ab8d"


def test_a_folder_install_names_the_folder() -> None:
    record = {"url": "file:///home/brian/PhD/kennis", "dir_info": {"editable": True}}

    assert installation.source_of(json.dumps(record)) == (
        "editable, from /home/brian/PhD/kennis"
    )


def test_an_install_from_an_index_names_nothing() -> None:
    assert installation.source_of(None) is None


def test_an_unreadable_record_names_nothing() -> None:
    assert installation.source_of("not json") is None


def test_the_version_line_carries_the_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(installation, "source", lambda: "git dev-x, commit 1234567")

    result = CliRunner().invoke(main, ["--version"])

    assert result.exit_code == 0
    assert "(git dev-x, commit 1234567)" in result.output


def test_a_release_s_version_line_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(installation, "source", lambda: None)

    result = CliRunner().invoke(main, ["--version"])

    assert result.output.strip().startswith("kennis, version ")
    assert "(" not in result.output
