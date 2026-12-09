"""`kennis search` and `kennis read`: the commands that use the index.

A sweep is the default and a named collection is a promise. The asymmetry
matters: a collection you never mentioned is simply not part of the answer,
while the one you named is what you asked for, and replying "no hits" when
the truth is "never indexed" is the failure this exists to prevent.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Final, get_args

import click

from kennis.cli import display
from kennis.cli.group import KennisCommand
from kennis.client import api
from kennis.context import existing_corpus
from kennis.engine.context.groups import CONTEXT_COLLECTION
from kennis.engine.corpus.schema import COLLECTION_NAMES
from kennis.engine.rag.modes import Mode
from kennis.render.words import SCORE_STYLES
from kennis.scopes import EVERY_SCOPE, SCOPE_NAMES

if TYPE_CHECKING:
    from kennis.engine.rag.models import Filter
    from kennis.engine.rag.search import ChunkRange
    from kennis.render.hits import Hit
    from kennis.render.words import ScoreStyle
    from kennis.retrieval import Skipped, Sweep

_MODES: Final[tuple[str, ...]] = get_args(Mode.__value__)

# Every scope the selector accepts, in the order the report prints them.
#
# **Context first, and that is an ordering by scope rather than by quality.**
# Unit 0 removed the cross-collection ranking because there is no common
# scale to rank on; this is not that. How specific a scope is - one project
# against the whole machine - is a fact about where knowledge lives, and a
# person asking a question inside a project is asking about that project.


# How many chunks either side of the anchor a passage carries. Named so
# that `--before`/`--after` can be told apart from an explicit value equal
# to the default, which is what makes refusing them possible.
_CONTEXT_DEFAULT: Final = 1


def _scopes(
    _context: click.Context, _parameter: click.Parameter, value: str
) -> tuple[str, ...] | None:
    """The selector's value as the scopes to search, or None for the
    default search, which is the setting's to say (#669).

    Comma-separated rather than a repeated flag. `click.Choice` cannot
    express a list, so the validation is here, and it names both the value
    it did not recognise and every value it would have - a bare "invalid
    choice" leaves the reader to find the four names somewhere else.

    Duplicates and order in the value are discarded: the report's order is
    the setting's and nothing a caller writes should change it.
    """
    from kennis.scopes import EVERY_SCOPE, SCOPE_NAMES

    asked = [part.strip() for part in value.split(",") if part.strip()]
    if not asked:
        raise click.BadParameter("name at least one scope, or 'all'")
    if EVERY_SCOPE in asked:
        if len(asked) > 1:
            raise click.BadParameter(
                f"'{EVERY_SCOPE}' already means every scope; "
                "drop it or name the scopes you want"
            )
        return None
    unknown = [name for name in asked if name not in SCOPE_NAMES]
    if unknown:
        raise click.BadParameter(
            f"unknown scope {', '.join(repr(name) for name in unknown)} - "
            f"choose from {', '.join((*SCOPE_NAMES, EVERY_SCOPE))}"
        )
    return tuple(name for name in SCOPE_NAMES if name in asked)


@click.command(name="search", cls=KennisCommand)
@click.argument("question")
@click.option(
    "--collection",
    "selected",
    metavar="SCOPES",
    default=EVERY_SCOPE,
    show_default=True,
    callback=_scopes,
    help="Comma-separated scopes to search: "
    + ", ".join((*SCOPE_NAMES, EVERY_SCOPE))
    + ". 'context' is this project's bundle; 'all' is the scopes the "
    "setting retrieval.default_collections lists.",
)
@click.option("-k", "--top-k", type=int, default=None, help="How many hits to show.")
@click.option(
    "--mode",
    type=click.Choice(_MODES),
    default=None,
    help="Retrieval method, overriding retrieval.corpus_method and "
    "retrieval.context_method. Falls back to bm25 against a lexical index.",
)
@click.option(
    "--group",
    metavar="PATTERN",
    help="Restrict to documents filed under a group, shell-style: 'botany', "
    "'physics/*'. Quote it - your shell expands an unquoted '*' first.",
)
@click.option(
    "--project",
    help="Docs only: an alias for --group, since a page's project is its group.",
)
@click.option(
    "--version",
    "versions",
    multiple=True,
    metavar="VERSION",
    help="Docs versions to search, repeatable: '2.12', 'pydantic=2.12', or "
    "'all'. Each project's current version without it.",
)
@click.option(
    "--tag",
    "tags",
    multiple=True,
    metavar="NAME",
    help="Keep only passages and documents tagged NAME (see kennis tags); "
    "repeated, only those carrying every tag. Ranking is unchanged.",
)
@click.option(
    "--owner",
    "owners",
    multiple=True,
    metavar="OWNER",
    help="Keep only what OWNER owns, repeatable: 'user' for your own, or "
    "'pack:<id>' for one installed pack's, wherever it is filed.",
)
@click.option(
    "--all-projects",
    is_flag=True,
    help="Search every project's context that `kennis context list` knows, "
    "not only this project's.",
)
@click.option(
    "--snippet",
    type=click.Choice(["none", "short", "full"]),
    default="short",
    show_default=True,
    help="How much of each hit's text to show.",
)
@click.option(
    "--scores",
    type=click.Choice(SCORE_STYLES),
    default=None,
    help="How well each hit matched: a level, the raw per-leg numbers, or nothing. "
    "Default: the setting retrieval.scores, human unless changed.",
)
def search_command(
    question: str,
    selected: tuple[str, ...] | None,
    top_k: int | None,
    mode: str | None,
    group: str | None,
    project: str | None,
    versions: tuple[str, ...],
    tags: tuple[str, ...],
    owners: tuple[str, ...],
    all_projects: bool,
    snippet: str,
    scores: str | None,
) -> None:
    """Search the corpus and this project's context, and print the best
    passages.

    **`context` is a scope, not a separate command.** The question a reader
    is answering is which scopes to look in - this project, the machine, or
    both - and that is one question, so it is one option. Without
    `--collection` every scope the setting `retrieval.default_collections`
    lists is searched, if it has an index.

    A scope you name is a promise and a scope you did not is not: asking for
    `context` outside a project is an error, while a sweep that finds no
    bundle simply reports what it did search.
    """
    from kennis.engine.context.bundle import find_bundle
    from kennis.engine.context.projects import present_bundles
    from kennis.render.words import (
        describe_lexical_fallback,
        describe_other_model,
        describe_unembedded,
    )
    from kennis.scopes import SCOPE_NAMES

    if group is not None and project is not None:
        raise display.CliError("--project is an alias for --group; pass one of them.")
    # A scope the reader named is a promise; one swept into is not.
    # Not inferred from the count inside the sweep, because "fewer
    # than all" and "asked for by name" are different facts that
    # happen to coincide here.
    named = selected is not None and len(selected) < len(SCOPE_NAMES)
    bundle = find_bundle(Path.cwd())
    others = present_bundles() if all_projects else ()
    filters = _filters(group if group is not None else project)

    # No corpus, no service to search with: refused, naming `corpus init`,
    # even inside a project, because nothing searches a bundle but the
    # service (14e).
    found = api.sweep(
        existing_corpus().corpus_root,
        question,
        scopes=selected,
        named=named,
        top_k=top_k,
        filters=filters,
        mode=mode,
        versions=versions,
        bundle=bundle,
        others=others,
        tags=tags,
        owners=owners,
    )
    for name in found.degraded:
        display.note(describe_lexical_fallback(name))
    # Searched with another model, or not by meaning at all, each with its
    # way out (issue #16).
    for other in found.other_models:
        display.note(
            describe_other_model(
                other.name,
                built_backend=other.built_backend,
                built_model=other.built_model,
                configured_backend=other.configured_backend,
                configured_model=other.configured_model,
            )
        )
        display.next_step(other.resolution)
    for unembedded in found.unembedded:
        display.warning(describe_unembedded(unembedded.name, unembedded.reason))
        if unembedded.resolution is not None:
            display.next_step(unembedded.resolution)

    _report(
        found,
        snippet,
        scores if scores is not None else existing_corpus().settings.retrieval.scores,
    )


def _report(found: Sweep, snippet: str, scores: str) -> None:
    """One group per collection, each with its own ranking and its own scale.

    Not one merged list. There is no common quality scale between
    collections indexed differently, so every single-column ordering is a
    policy presented as a measurement - and the fused score it would sort on
    is biased by leg count besides (#229). Grouping states what kennis knows:
    it ranks within a collection, and across them it only presents.
    """
    from kennis.render.hits import basis_phrase, best_lexical, rendered_hit, summary_of
    from kennis.render.words import describe_left_out, describe_skipped, group_title

    # Grouped by the command they share rather than one line per scope.
    # On a corpus with only notes indexed, a warning per collection is two
    # thirds of the output before the answer, and the reader learns the
    # same thing from one - but two scopes needing different commands need
    # different lines, which is why the grouping is by resolution.
    for resolution, names in _by_resolution(found.skipped).items():
        display.note(describe_skipped(names))
        display.next_step(resolution)
    if found.left_out:
        # Not a next step: the command that reaches one carries the
        # question, and a remedy is only ever a line that runs as printed.
        display.note(f"{describe_left_out(found.left_out)} (--collection searches one)")

    groups = found.groups
    if not groups:
        display.operation("Searched", ", ".join(found.searched))
        display.note("no matching passages")
        return

    everything = [hit for hits in groups.values() for hit in hits]
    style = _score_style(everything, _as_score_style(scores))
    display.operation("Found", summary_of(groups))
    for name, hits in groups.items():
        display.info()
        display.operation(group_title(name), basis_phrase(hits, style))
        # Per group, which is what it wanted to be: the objection its old
        # docstring recorded - that a per-collection best makes every
        # collection's top hit "very high" - only bit while one column
        # served every collection. Each group now carries a line saying its
        # band is relative. Concern #231.
        best = best_lexical(hits)
        for rank, hit in enumerate(hits, start=1):
            # Through `rendered_hit`, not by assembling the parts here.
            # Sharing the pieces would let the two front ends put them
            # together differently, which is the drift section 20's
            # byte-identical rule exists to prevent - the command line
            # decides styling and indentation and nothing else.
            shown = rendered_hit(
                hit, rank=rank, style=style, best=best, snippet=snippet
            )
            display.hit(shown.headline)
            display.hit_detail(shown.detail)
            # The command line's own line, after the shared ones: an agent
            # is told to cite through `cite` and never to write a link, so
            # the MCP server's search answer has none.
            link = _link_of(hit)
            if link is not None:
                display.hit_link(link)
            # A comment hit quotes the words it is about, then its comment.
            if shown.quote is not None:
                display.body(f'"{shown.quote}"', indent="      ")
            if shown.body is not None:
                display.body(shown.body, indent="      ")
    _read_hint(everything)


def _link_of(hit: Hit) -> str | None:
    """The `kennis://` link that opens the hit, for a corpus or a project
    hit alike (#622); None only for a project hit whose project has no name
    here, which a search does not produce."""
    from kennis.engine.context.groups import is_bundle_group
    from kennis.engine.corpus.schema import COLLECTION_NAMES
    from kennis.links import context_link, link_to

    chunk = hit.result.chunk
    if hit.annotation is not None:
        return hit.annotation.link
    if hit.collection in COLLECTION_NAMES:
        return link_to(chunk.document_id, chunk.chunk_index)
    if is_bundle_group(hit.collection) and hit.project:
        return context_link(hit.project, chunk.document_id, chunk.chunk_index)
    return None


def _by_resolution(skipped: Sequence[Skipped]) -> dict[str, list[str]]:
    """The skipped scopes grouped by one command that covers them all.

    Insertion-ordered, so the scopes appear in `SCOPE_NAMES` order and
    the report does not reshuffle itself as the corpus changes.

    Here rather than in `retrieval`: it is a decision about how this
    report reads. A page lists skipped scopes one per row with each
    one's own command, and the sweep should not have chosen for it.

    **Two or more corpus collections collapse onto `kennis corpus
    index`**, which builds all of them, rather than onto a line each
    naming `--collection <name>`. Grouping by `Skipped.resolution`
    alone could never merge anything, because every collection's
    resolution names itself - which is what the extraction lost and
    the old fixture could not see, having only ever one scope to
    skip. Concern #341.
    """
    from kennis.engine.corpus.schema import COLLECTION_NAMES

    corpus_scopes = [scope.name for scope in skipped if scope.name in COLLECTION_NAMES]
    grouped: dict[str, list[str]] = {}
    for scope in skipped:
        shared = scope.name in COLLECTION_NAMES and len(corpus_scopes) > 1
        resolution = "kennis corpus index" if shared else scope.resolution
        grouped.setdefault(resolution, []).append(scope.name)
    return grouped


def _read_hint(hits: list[Hit]) -> None:
    """The one command the report ends with, or nothing.

    Once for the report, not per group and not per hit. Rule 4.4 - it runs
    as printed - and the coordinates it needs are on every hit line above.
    The first hit rather than the best one, because there is no "best"
    across groups to name.

    **The first hit `kennis read` can resolve**, which is not always the
    first hit printed. `read` takes a corpus handle and a bundle document is
    addressed by path, so a hint built from a context hit would print a
    command that fails - and context is printed first. A context-only report
    therefore ends with no command at all, which is right: each hit's handle
    line is already the path, and opening a file in your own project is not
    something kennis has a verb for.
    """
    from kennis.engine.corpus.schema import COLLECTION_NAMES
    from kennis.render.hits import around

    readable = next((hit for hit in hits if hit.collection in COLLECTION_NAMES), None)
    if readable is None:
        return
    chunk = readable.result.chunk
    display.info()
    display.next_step(
        f"kennis read {chunk.document_id} --chunks {around(chunk.chunk_index)}",
        note="to read one in context",
    )


def _score_style(hits: list[Hit], asked: ScoreStyle) -> ScoreStyle:
    """The score rendering that can actually be produced, and the note.

    The decision is `score_style_for`, shared, because the MCP server
    faces the same uncalibrated model. **Only the sentence is here**: a
    command line says it above the report, and a tool would either fold
    it into its payload or leave it out, so the choice does not belong
    beside the decision.
    """
    from kennis.render.hits import score_style_for

    style, degraded = score_style_for(hits, asked)
    if degraded:
        display.note(
            "no relevance band is calibrated for this embedding model, so these "
            "are the raw scores"
        )
    return style


def _as_score_style(asked: str) -> ScoreStyle:
    """`asked` as the shared renderer's own type.

    The same narrowing `_as_mode` does and for the same reason: click's
    `Choice` is built from `SCORE_STYLES`, so nothing else reaches here
    except through a settings file that pydantic has already checked.
    """
    from kennis.render.words import SCORE_STYLES

    if asked not in SCORE_STYLES:
        raise display.CliError(f"unknown score style '{asked}'")
    return "raw" if asked == "raw" else "none" if asked == "none" else "human"


def _filters(group: str | None) -> list[Filter] | None:
    """The metadata predicates a search runs with: `group_filters`, which
    the MCP `search`'s `groups` builds too."""
    from kennis.engine.rag.models import group_filters

    return group_filters(() if group is None else (group,))


@click.command(name="read", cls=KennisCommand)
@click.argument("handle")
@click.option(
    "--collection",
    type=click.Choice((*COLLECTION_NAMES, CONTEXT_COLLECTION)),
    help="Look only here. All three corpus collections by default.",
)
@click.option(
    "--chunks",
    "chunk_range",
    metavar="RANGE",
    default=None,
    help="Read these chunks instead of the whole document, python-style: "
    "'3', '0:3', '2:', ':3', '-1'. No step - a passage is contiguous.",
)
@click.option(
    "--frontmatter",
    is_flag=True,
    help="Print only the document's YAML frontmatter.",
)
def read_command(
    handle: str,
    collection: str | None,
    chunk_range: str | None,
    frontmatter: bool,
) -> None:
    """Print a document, or the passage around one of its chunks.

    **`HANDLE` is anything that names the document**: its identifier, its
    title, the filename it has on disk with or without the extension, a
    paper's citekey or arXiv identifier or DOI, a docs page's
    `project/page`. The same resolution `corpus remove` and `corpus move`
    use, so a handle that works for one works for all of them.

    Without `--chunks` the document is read **from the corpus**, not from
    the index, and a document that has never been indexed is still readable.
    With `--chunks` the passage is stitched out of the index, which is what a
    search hit's coordinates address - so that one, and only that one, needs
    `kennis corpus index` to have run.

    **`--chunks` is a python slice** over the document's own chunks: `3` is
    one, `0:3` is the first three, `2:` runs to the end, `-1` is the last.
    There is no step, because a passage that is not contiguous is not a
    passage. It is an option value rather than a bracket on the handle
    (`read x[0:3]`) because `[` and `]` are glob characters: the shell
    rewrites an unquoted bracket expression against whatever files are in the
    working directory, silently, and differently from one directory to the
    next. Concern #205.

    **One output contract either way: stdout is the text, stderr is the
    provenance.** `kennis read x > x.md` and `kennis read x --chunks 3 |
    less` both get the markdown and nothing else. A contract that changed
    with a flag would put a report line on the front of one of them.
    """
    from kennis.engine.context.groups import CONTEXT_COLLECTION
    from kennis.engine.rag.search import parse_chunk_range

    if collection == CONTEXT_COLLECTION:
        # Accepted by the option and refused here, rather than left to
        # click's "invalid choice: context". That message is accurate and
        # says nothing about why, and why is a decision rather than an
        # oversight: a bundle file is a file in the reader's own project, so
        # kennis has no verb for opening it. Search prints its path.
        raise display.CliError(
            "there is no read for a context file - a search hit's `path=` is "
            "the file itself, in this project, so open it with your own tools."
        )
    corpus_root = existing_corpus().corpus_root
    if chunk_range is None:
        _read_document(corpus_root, handle, collection, frontmatter=frontmatter)
        return
    if frontmatter:
        # Silently ignoring it is how a person concludes the command did not
        # work: it runs, it exits zero, and it does exactly what it would
        # have done without the flag.
        raise display.CliError(
            "--frontmatter reads only the frontmatter, which is not a span of "
            "chunks; drop --chunks to use it."
        )
    _read_span(corpus_root, handle, collection, chunks=parse_chunk_range(chunk_range))


def _read_document(
    corpus_root: Path, handle: str, collection: str | None, *, frontmatter: bool
) -> None:
    """The whole document, as markdown, on stdout.

    The provenance goes to stderr rather than being dropped: the reader of a
    terminal still wants to know which document answered, and the reader of
    a pipe must not be given a report line in the middle of their file. The
    same split `config show` makes.
    """
    from kennis.render.words import describe_document

    read = api.read_document(corpus_root, handle, collection, frontmatter=frontmatter)
    display.operation(
        "Read",
        describe_document(read.collection, read.document, corpus_root),
        stderr=True,
    )
    # One newline, however many the file ends with: none put the shell's
    # prompt on the document's last line (trial 4.3, #726).
    display.body(read.text.rstrip("\n") + "\n")


def _read_span(
    corpus_root: Path, handle: str, collection: str | None, *, chunks: ChunkRange
) -> None:
    """One range of a document's chunks, stitched out of the index."""
    from kennis.render.words import describe_span

    read = api.read_passage(corpus_root, handle, collection, chunks=chunks)
    display.operation(
        "Read", describe_span(read.collection, read.span, read.title), stderr=True
    )
    display.body(read.span.text)
