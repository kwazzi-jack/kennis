# Serve an agent

`kennis serve` runs an MCP server over stdin and stdout, so an agent -
Claude Code, VS Code, Copilot - can search the corpus, read what it
finds, and write a note back.

```
kennis serve
```

It is started by the agent, not by hand. Running it in a terminal gives you
a process waiting for JSON-RPC, and nothing else: **standard output is the
protocol**, so the command prints no banner, no report and no confirmation.

Install the extra first, since the server is not part of the base package:

```
uv tool install "kennis[mcp]"
```

Without the extra, `kennis serve` refuses with one line on standard error
naming this command, and the agent reports only that the connection closed.

The agent keeps the server it started for as long as its session lasts, so
after upgrading or reinstalling kennis, restart the agent's session (in
Claude Code, `/mcp reconnect kennis`). Until then, its server is still the
earlier installation's code, and every tool refuses, saying the process was
started before kennis was reinstalled.

## Point an agent at it

`kennis setup` does this, as its last step. Answering `claude-code` asks
Claude Code's own command to add kennis for every project - `claude mcp add
--scope user kennis -- <this kennis> serve`, with the full path of the
`kennis` you ran, since an agent starts the server with its own `PATH` -
and leaves an existing `kennis` server as it is. Answering `other` prints
the block below with that full path, to paste into another client's
configuration. kennis writes no other program's configuration file itself.

By hand, for Claude Code, add it to `~/.claude.json`:

```json
{
  "mcpServers": {
    "kennis": {
      "command": "kennis",
      "args": ["serve"]
    }
  }
}
```

Any client that speaks MCP over stdio works the same way: the command is
`kennis` and the argument is `serve`.

## What the agent is told

The server's instructions are **generated from the packs installed on this
machine**, not written in advance. An agent is told about the knowledge that
is actually here - which collections hold something, which packs declared
it, what the corpus is for - rather than about kennis in the abstract.

Install a pack, restart the agent, and the description changes. See
[Author a pack](author-a-pack.md).

## The seven tools

| tool | what it does |
|---|---|
| `list_corpus` | what the corpus holds, per collection or in summary, with each docs project's versions, the tags in use and the installed packs |
| `search` | search the collections its `collections` argument names, among them this project's `.context/` bundle, or all of them |
| `read` | read passages from notes, literature or documentation, several at once |
| `figure` | look at figures a document links, as images, up to four at once |
| `cite` | a citation, its reference and its `kennis://` link for each passage cited, several at once |
| `remember` | write one note |
| `tag` | tag passages or documents, or take tags off them, several at once |

`search` answers in one group per collection, each ranked on its own, as
`kennis search` does. Its arguments:

| argument | what it does |
|---|---|
| `collections` | required: `["all"]`, or any of `notes`, `literature`, `docs` and `context`. `all` is the collections the setting `retrieval.default_collections` lists, which is all four unless you narrowed it: each that has an index is searched, one that has none is named with the command that builds it, and one the setting leaves out is named so that the agent can ask for it. A collection named here that has no index is an error. |
| `top_k` | how many hits each collection gives, 5 unless given |
| `version` | for `docs`: each project's current version is searched unless this names others, as `kennis search --version` does |
| `projects` | for `context`: `"all"` for every project on this machine, or a list of project names |
| `tags` | keeps the search to what carries every tag named; `list_corpus` names the tags in use |

A hit in `context` is a file in the project's own repository, so the agent
opens it with its own file tools; `read` is for the other three. `remember`
and `tag` are the only tools that write.

Before version 0.15 there were four search tools and three read tools, one
per collection. An agent's saved instructions that name `search_notes` or
`read_literature` need `search` and `read` instead.

`read` is **batched**: it takes a list of requests, each naming a document
and optionally a chunk and how much either side of it to include. Each
answer opens by naming the collection its document is in. An agent that has just run a search has several hits to follow, and
one round trip is better than five.

`figure` answers the images a passage links. `read` shows a figure as a
link and its caption, and the agent passes the link's target to `figure` to
see it. It answers only what the document's own text links as an image:

- an image kept beside the document is answered at once;
- an image held at a web site, as for a paper read from arXiv's HTML, is
  fetched only from a site you trust, since fetching it tells the site which
  document is being read (see below). The site's `robots.txt` is honoured,
  so a figure from arxiv.org can take 15 seconds. A fetched figure is kept
  in kennis's state folder, not in the corpus, and is not fetched twice;
- a figure larger than 3 MB is refused.

### Figures from a site {#figures-from-sites}

The sites you trust are the setting `figures.trusted_hosts`. When the agent
asks for a figure from a site not in it, kennis asks **you**, through the
agent's client, with three answers:

| answer | what kennis does |
|---|---|
| Fetch it this time | fetches the figures of this request from that site; saves nothing |
| Always fetch figures from this site | adds the site to `figures.trusted_hosts`, as `kennis config set` would, then fetches |
| Do not fetch | fetches nothing, and tells the agent you declined |

The question goes to the client's own window, not to the agent, so the
agent cannot answer it for you. A client that answers such questions by
itself, without showing them, would make the choice on your behalf; kennis
cannot tell such a client apart.

Some clients cannot show a question from a server. The agent is then told
that kennis could not ask, and you can trust the site yourself, either in the
window (Settings, the **Documents** tab, under **Reading**; see
[Use the window](the-interface.md)) or on the command line, naming every site
to trust:

```
$ kennis config set figures.trusted_hosts "arxiv.org"
```

kennis never asks about a figure it could not fetch whatever you answered:
an address over plain HTTP, and a figure arXiv's own HTML version lacks
(see [Known issues](../reference/known-issues.md#arxiv-missing-figures)).

`cite` is batched the same way. The agent is told to cite through it rather
than write a citation or a link itself, so a citation always names a document
kennis holds and its link always opens the passage; see
[Cite a passage and open it](cite-and-open.md).

Each reply is capped, so a request for a long document returns what fits and
says that it did rather than filling the agent's context window.

## What `remember` will and will not do

`remember` writes one note per call
into the corpus: committed to its history, and searchable months from now.

It has **no interactive path**. Anything unresolved has to have been an
argument - there is no prompting, no reading from standard input, and no
fallback. `to_context=True` writes into this project's bundle instead, and
**fails when there is no bundle here** rather than quietly writing to notes,
because recording a project decision somewhere machine-global and reporting
success would be worse than not recording it.

The corpus write takes the corpus lock and commits. The bundle write does
neither, because that repository is yours.

## What `tag` will and will not do

`tag` names each passage as a search hit gives it - a `document_id`, or a
context hit's `path`, with its `chunk` - exactly as `cite` does, so it can
only tag what kennis holds. To tag one sentence rather than the whole
chunk, it gives the sentence's words as `quote`; they must occur exactly
once in that chunk (or, with no chunk, in the document), or the request is
refused with how often they do, so a tag never lands on a guess. The agent
is told to tag only when you ask it to tag, bookmark or gather passages. If any passage in a call cannot be
found, nothing is tagged, and each problem is named at its position. Tags
are kept where `kennis tag` keeps them; see
[Tag passages and documents](tag-passages.md).

## Searching the same thing two ways

What the agent sees for a hit is byte for byte what `kennis search` prints
in a terminal. That is deliberate: it means you can use the command line to
see exactly what an agent is being told, without guessing.

```
kennis search "reciprocal rank fusion" --collection notes
```

## What the server does not do

- It does not register itself with any client. Adding it to a
  configuration file is yours to do.
- It reports progress in its replies rather than as protocol
  notifications, so a long operation is quiet until it finishes.
- It serves one machine's corpus over stdio. There is no network
  listener and no second server.
