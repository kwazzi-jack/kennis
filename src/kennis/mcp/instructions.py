"""What the server tells a model about itself.

Design section 11. Half of this is written and half is generated: the
written half explains kennis - the collections, that ids are surrogates,
what a `context` hit is - and the generated half names what *this*
installation holds, from the packs that are actually installed.

Three things that buys, and they are the reason the block is generated
rather than written. It adapts to the machine instead of claiming
knowledge that is not there. The holdings are the same bytes `kennis
pack list` prints, so what a user reads and what a model reads cannot
drift. And the injection surface is a pair of length-capped plain-text
fields inside a pack's identity block, rather than free-form prose
spliced into a system prompt.

**It costs tokens on every session.** Changing its shape is a deliberate
decision, not something folded into an unrelated change.
"""

from __future__ import annotations

from collections.abc import Sequence

from kennis.engine.pack.installed import InstalledPack
from kennis.render.packs import describe_holdings

_ABOUT = """\
kennis holds durable knowledge for this machine and this project, and
serves it over search and read. It knows nothing about any subject on its
own: what it holds arrives as packs, and the list below is what this
installation actually has.

## The collections

- `notes` - machine-global. The user's own notes - their conventions,
  their decisions, anything they asked kennis to remember - and the notes
  installed packs ship, filed under `notes/<pack id>/`. A hit from a
  pack's note says `pack:<id>` beside its handle; the user's own say
  nothing. Only the user's own record what this user decided: search with
  `owners=["user"]` for those, or `owners=["pack:<id>"]` for one pack's,
  and prefer the user's own when a question is about this user rather
  than about upstream behaviour.
- `literature` - papers, with their bibliographic metadata.
- `docs` - documentation sites, one folder per project and version.
  `search` reads each project's current version unless given others, as
  `version=["2.12"]`, `version=["pydantic=2.12"]` or `version=["all"]`;
  `list_corpus` says which versions are held.
- `context` - the current project's `.context/` bundle, committed with
  the repository. Project-specific conventions and decisions.
- `annotations` - the user's comments on passages of documents in the
  others: each hit quotes the passage and gives the comment, and its
  handle names the document and chunk for `read`.

## Search locates; read expands

`search` searches the collections you name in `collections`, or those the
user's settings list for `["all"]`, and returns ranked hits grouped by
collection, each with a score, a source and a bounded snippet. It is a
coordinate, not an answer. When a snippet is on-topic but cut off, follow
up with `read`, which takes a list of requests, so follow up several hits
in one call rather than one at a time. Relevance is ranked within a
collection and is not comparable between two.

A `context` hit is the exception: it is a file location in the user's
own repository, which you open with your native file tools.

A search always answers with its nearest passages, whether or not any of
them is about the question, so judge a hit by what it says, not by its
rank or its band. When searching every collection, in more than one
wording, finds nothing that answers the question, say that kennis may not
hold it - never answer from general knowledge as though kennis had said
it - and suggest the user add a source that would: a paper, a docs site,
or a note.

A passage shows a figure as a link and its caption. `figure` answers the
image itself, for the links you name; call it only when seeing the figure
matters, since an image costs far more to read than text. A figure held
at a site the user has not trusted is fetched only if they agree when kennis
asks them; that decision is theirs, never yours.

Call `list_corpus` when you need to know what a collection *contains*
rather than what matches a query - which docs projects exist before
filtering a search by one, or whether a paper is held at all.

## Citing

When an answer rests on a passage from `notes`, `literature`, `docs` or a
project's context, cite it with `cite`, giving every hit you rely on in one
call: a corpus hit by its `document_id`, a context hit by its `path`, each
with its `chunk`. Write each citation as its `markdown` line gives it, a
link that opens the passage in the user's kennis window; where a link
cannot be shown, write the citation and then its `kennis://` link. Never
compose a citation or a `kennis://` link yourself.

## Writing

`remember` and `tag` are the only tools here that change anything. What
they write is durable: it goes into the user's corpus or into this
project's `.context/` bundle, is kept, and comes back long after this
conversation. Use `remember` for what the user has decided, corrected or
asked to be kept - not for working state, and not without their say-so.

## Tags

A tag is a name the user put on a document or a passage, such as
`calibration` or `to-cite`; `list_corpus` names the tags in use. Give
`search` its `tags` to search only what carries them. Tag with `tag`
when the user asks you to tag, bookmark or gather passages, naming each as
its hit gives it, as for `cite`.

## Handles

A `document_id` is an opaque surrogate, not a title, a citekey or a path.
Copy it from a hit or from `list_corpus`; never construct or guess one.\
"""

_NOTHING_HELD = """\


## What this kennis holds

This installation holds no packs, so the collections above may be empty.
Search them before concluding anything about what is or is not here, and
say plainly when a search returns nothing rather than answering from
general knowledge.\
"""


def instructions_for(packs: Sequence[InstalledPack]) -> str:
    """The block this server is started with.

    `packs` is what is installed now, read at startup. A pack added
    later is not reflected until the server restarts, which is the same
    bargain every MCP client makes with its server's tool list.
    """
    holdings = describe_holdings(packs)
    if not holdings:
        return _ABOUT + _NOTHING_HELD
    named = "\n".join(f"  {line}" for line in holdings)
    return f"{_ABOUT}\n\n## What this kennis holds\n\n{named}"


__all__ = ["instructions_for"]
