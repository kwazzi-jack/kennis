"""The corpus as a git repository: initialising it, and recording each change.

Git is a requirement rather than an option. Design section 19 argues that
case from index freshness: a corpus where history is optional needs a second
implementation of "what changed since the index was built" for the case where
git is absent, and two implementations of one question drift apart.

So `corpus init` either produces a working repository or produces nothing at
all - the binary is checked before any directory is created, because a
half-made corpus on a machine without git is worse than a clear refusal.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from kennis.engine.corpus.schema import COLLECTION_NAMES
from kennis.engine.errors import CorpusExists, CorpusNotFound, HistoryUnwritable
from kennis.engine.history.git import git, git_binary, git_content

_GITATTRIBUTES: Final = """\
# Line endings belong to the repository, not to the machine. Git for Windows
# defaults to core.autocrlf=true, which rewrites LF as CRLF whenever it puts
# a file into the working tree - including the per-path `git checkout` that
# restores a hand deletion, which runs on three of the five mutating
# operations. A content digest is taken over the working tree, so without
# this a document restored on Windows stops matching the pack it came from
# and the mismatch is reported as tampering. Concerns #384, #386.
* text=auto eol=lf

# The index is generated, binary, and rebuilt wholesale. Git must not try to
# diff or merge it as text: doing so is slow, produces nothing a person can
# read, and can write conflict markers into the middle of a numpy array.
# `-text` as well as `-diff`, because the rule above would otherwise leave
# a generated artefact to `text=auto`'s content sniffing; these are known
# to be binary and saying so is cheaper than being right by accident.
# A later rule wins, so these override the `*` above.
*.npy binary
*.jsonl -diff
index/** -diff -text
"""

_GITIGNORE: Final = """\
# The lock one kennis process holds while it writes. It lives inside the
# corpus because that is what it guards, and it is not part of it.
.kennis.lock

# The index is derived, and is rebuilt rather than kept (Brian, 2026-10-12).
# History records only which index each collection is reading - its
# pointer - and how that index was built - its binding - which are a few
# hundred bytes. Everything else under `index/` is ignored: the chunks, the
# BM25 tables, the vectors, the manifest, the vector cache, the build lock
# and the directories a swap stages or retires. Tracked, a rebuild of one
# collection added its whole index to history, and `remember` rebuilds on
# every call: 300 notes grew `.git` by about 320 KB per note remembered.
#
# Git cannot re-include a file inside a directory it has excluded, so the
# two levels of directories are re-included first, then the two files, and
# the hidden staging and retiring directories are excluded last, because a
# staged `binding.json` must never be committed by another process's
# `git add --all .`.
index/**
!index/*/
!index/*/latest.json
!index/*/*/
!index/*/*/binding.json
index/*/.*/
index/*/vectors/

# The pack store: a cache of what each provider last handed kennis. Derived,
# re-pushed by the provider's next run, and deliberately not history.
packs/
"""

_README: Final = """\
# kennis corpus

This directory is a kennis corpus: documents, their metadata, and the search
index built from them. It is a git repository so that every change kennis
makes is recorded and reversible. The index is derived, so history records
only which index each collection reads; `kennis corpus index` rebuilds it.

## What is in here

Converted third-party text. Papers, documentation pages and web pages are
fetched and converted to markdown for local search, and the result is stored
here alongside the bibliographic metadata identifying where each came from.
**The copyright in that text belongs to whoever wrote it**, not to you and not
to kennis.

## kennis will never create a remote

Nothing in kennis pushes, and nothing configures a remote. That is deliberate,
because the contents above are not yours to publish. If you add a remote
yourself, you are choosing to redistribute third-party text, and the licence
terms of every document in here become your problem.

Backup and transfer without a remote is what `git bundle` is for.
"""


@dataclass(frozen=True, slots=True)
class Repository:
    """A corpus's git repository."""

    root: Path

    def head(self) -> str | None:
        """The commit the corpus is at, or None if it has no commits yet."""
        self._require_repository()
        result = git(["rev-parse", "HEAD"], cwd=self.root)
        return result.stdout.strip() if result.ok else None

    def is_clean(self) -> bool:
        """Whether the working tree matches the last commit.

        Untracked files count as unclean: a file someone dropped into the
        corpus is a change kennis has not recorded, which is exactly what
        out-of-band detection needs to see.
        """
        self._require_repository()
        return not git(["status", "--porcelain"], cwd=self.root).lines()

    def commit(self, operation: str, *, scope: str, summary: str) -> str | None:
        """Record everything in the working tree as one commit.

        Returns the new commit, or **None when there was nothing to record**.
        Re-adding a document that was already there changes no file, and
        neither available alternative is right: an empty commit fills history
        with noise, and raising fails a command that succeeded.

        The message is structured because something parses it later - `corpus
        history` - and because a person reading `git log` in their corpus
        should see what kennis did rather than "update".
        """
        self._require_repository()
        staged = git(["add", "--all", "."], cwd=self.root)
        if not staged.ok:
            raise HistoryUnwritable(
                f"the corpus at {self.root} was written but could not be "
                f"staged: {staged.stderr.strip()}",
                resolution=self._status_command(),
            )
        if not git(["diff", "--cached", "--name-only"], cwd=self.root).lines():
            return None

        message = f"{operation}({scope}): {summary}"
        recorded = git(["commit", "-m", message], cwd=self.root)
        if not recorded.ok:
            raise HistoryUnwritable(
                f"the corpus at {self.root} was written but could not be "
                "committed: "
                f"{recorded.stderr.strip() or recorded.stdout.strip()}",
                resolution=self._status_command(),
            )
        return self.head()

    def _status_command(self) -> str:
        """What shows the uncommitted state a failed commit left, as a
        command that runs as printed wherever the corpus is."""
        return f"git -C {shlex.quote(str(self.root))} status"

    def has_commit(self, commit: str) -> bool:
        """Whether this repository holds `commit`.

        An index built on another machine names a commit that is not here,
        and the honest answer to a freshness question about it is that it
        cannot be answered - never that the answer is yes.
        """
        self._require_repository()
        return git(["cat-file", "-e", f"{commit}^{{commit}}"], cwd=self.root).ok

    def diff_names(self, commit: str, *, scope: str) -> list[tuple[str, str]]:
        """`(status, path)` for everything that changed since `commit`.

        Scoped to one directory, because the index lives in this same
        repository and is rewritten wholesale by every build - an unscoped
        query would call every index stale the moment it was written.

        A rename arrives as `R100`, then the old path, then the new one, and
        is read in the safe direction: the old path is gone and the new one is
        added. Whether git detects a rename at all depends on a similarity
        heuristic, and a document that moved is one the index no longer points
        at correctly either way.

        `-z` because git quotes any path it considers unusual, which includes
        every non-ASCII one, and a quoted path names no file. Under `-z` the
        status and the path are separate records rather than tab-separated
        fields, so this walks records rather than splitting lines.
        """
        self._require_repository()
        result = git(
            ["diff", "--name-status", "-z", commit, "HEAD", "--", scope],
            cwd=self.root,
        )
        records = result.records()
        changes: list[tuple[str, str]] = []
        position = 0
        while position < len(records):
            status = records[position]
            # A rename or copy carries two paths, in the order old, new. Every
            # other status carries one. Reading the count from the status is
            # what keeps the walk in step; guessing it loses the whole tail.
            renamed = status.startswith(("R", "C"))
            wanted = 2 if renamed else 1
            if position + wanted > len(records) - 1:
                break
            if renamed:
                changes.append(("D", records[position + 1]))
                changes.append(("A", records[position + 2]))
            else:
                changes.append((status[0], records[position + 1]))
            position += wanted + 1
        return changes

    def status_names(self, *, scope: str) -> list[tuple[str, str]]:
        """`(status, path)` for everything not yet committed.

        The diff between two commits cannot see uncommitted work, and a
        document someone edited by hand is a change the index does not know
        about just as surely as a committed one.

        `-z` for the same reason as `diff_names`: a quoted path names no
        file. It also removes the ` -> ` parsing the joined format needed,
        which a document called `a -> b.md` would have been misread by.
        """
        self._require_repository()
        result = git(["status", "--porcelain", "-z", "--", scope], cwd=self.root)
        records = result.records()
        changes: list[tuple[str, str]] = []
        position = 0
        while position < len(records):
            record = records[position]
            position += 1
            # Porcelain v1 is two status characters then a space then the
            # path, and either character may itself be a space - so this is a
            # fixed-width read, not a split. ` M notes/a.md` has an empty
            # index status and a modified work tree.
            if len(record) < 4:
                continue
            code, path = record[:2], record[3:]
            if not path:
                continue
            # A rename carries the old path in the *next* record, and puts the
            # new one first - the opposite order to `diff --name-status -z`.
            if "R" in code or "C" in code:
                if position < len(records):
                    changes.append(("D", records[position]))
                    position += 1
                changes.append(("A", path))
                continue
            # `??` is untracked, which in a corpus means a file that is there
            # and was never recorded: an addition.
            if code == "??" or "A" in code:
                changes.append(("A", path))
            elif "D" in code:
                changes.append(("D", path))
            else:
                changes.append(("M", path))
        return changes

    def show(self, commit: str, path: str) -> str | None:
        """The text of `path` as of `commit`, or None if it was not there or
        is not text.

        The only way to read a document that has been deleted: the file is
        gone from the working tree, and knowing what was lost is the whole
        point of noticing.

        **None for a file that is not UTF-8**, an image beside a document or
        a `.md` saved in another encoding. So None does not say the path was
        absent - `holds` says that. Read as bytes and decoded here
        (`git_content`): this is a file's content, not text git composed.
        """
        self._require_repository()
        content = git_content(["show", f"{commit}:{path}"], cwd=self.root)
        if content is None:
            return None
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            return None
        # What reading it as text did before: one line ending, whatever a
        # hand-made commit stored.
        return text.replace("\r\n", "\n")

    def last_change(self, path: str) -> str | None:
        """The last commit that touched `path`, a file or a directory, or
        None when none did.

        A removal, an edit and an add back are each a commit touching the
        document's files, so this differs after any of them (#734).
        """
        self._require_repository()
        result = git(["log", "-1", "--format=%H", "--", path], cwd=self.root)
        return (result.stdout.strip() or None) if result.ok else None

    def holds(self, commit: str, path: str) -> bool:
        """Whether `commit` has a file at `path`, read or unreadable.

        Asked of git's object store without the content, so it is as true of
        an image as of a document. A directory is not a file.
        """
        self._require_repository()
        result = git(["cat-file", "-t", f"{commit}:{path}"], cwd=self.root)
        return result.ok and result.stdout.strip() == "blob"

    def restore(self, path: str, *, commit: str = "HEAD") -> bool:
        """Put `path` back as it was at `commit`.

        **Per path, never a whole-tree reset.** A reset would also discard
        edits elsewhere in the working tree, and an edit is something kennis
        must never discard on its own initiative.
        """
        self._require_repository()
        return git(["checkout", commit, "--", path], cwd=self.root).ok

    def move_head(self, commit: str) -> None:
        """Point HEAD and the staging area at `commit`, leaving the working
        tree as it is: what a rollback uses after putting back the paths it
        placed, so a person's edit elsewhere stays (#507)."""
        self._require_repository()
        moved = git(["reset", "--mixed", "-q", commit], cwd=self.root)
        if not moved.ok:
            raise HistoryUnwritable(
                f"the corpus at {self.root} could not be returned to {commit}: "
                f"{moved.stderr.strip()}",
                resolution=self._status_command(),
            )

    def _require_repository(self) -> None:
        if not (self.root / ".git").is_dir():
            raise CorpusNotFound(
                f"{self.root} is not a kennis corpus",
                resolution=f"kennis corpus init {self.root}",
            )


def initialise_corpus(root: Path) -> Repository:
    """Create a corpus at `root` and record its scaffolding as one commit.

    **The git binary is located before anything is written.** The plan asks
    that a machine without git fails here with a clear message and no
    partially initialised state, and the only way to promise that is to find
    out first.
    """
    git_binary()
    if (root / ".git").exists():
        raise CorpusExists(f"{root} is already a kennis corpus")

    root.mkdir(parents=True, exist_ok=True)
    for name in COLLECTION_NAMES:
        (root / name).mkdir(exist_ok=True)

    started = git(["init"], cwd=root)
    if not started.ok:
        raise HistoryUnwritable(
            f"git could not initialise a repository at {root}: {started.stderr.strip()}"
        )

    (root / ".gitattributes").write_text(_GITATTRIBUTES, encoding="utf-8", newline="\n")
    (root / ".gitignore").write_text(_GITIGNORE, encoding="utf-8", newline="\n")
    (root / "README.md").write_text(_README, encoding="utf-8", newline="\n")
    # An empty collection directory is invisible to git, so the corpus would
    # commit with no collections in it and `corpus status` on a fresh clone
    # would find nothing. A `.gitkeep` is the conventional answer and says
    # what it is.
    for name in COLLECTION_NAMES:
        (root / name / ".gitkeep").write_text("", encoding="utf-8", newline="\n")

    repository = Repository(root)
    # Committed rather than left in the working tree: a repository with no
    # commits makes every later `git diff <commit>` a special case, and the
    # index records the commit it was built from.
    repository.commit("init", scope="corpus", summary="create the corpus")
    return repository
