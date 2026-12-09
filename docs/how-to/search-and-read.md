# Search and read

## Search

```
kennis search "why do we combine rankings instead of scores"
```

A hit looks like this:

```
Found 3 in notes

Notes keywords as a fraction of the best match here, meaning as an absolute cosine
  [1] Why fusion uses ranks
      keywords: very high  meaning: high  id=t1pukd6jxw chunk=0
      kennis://open/t1pukd6jxw/0
      # Why fusion uses ranks Reciprocal rank fusion scores a chunk by
      1/(60+rank) summed over the legs that ranked it, so agreement
      between two methods that fail differently is what wins.
  ...
```

Each hit has up to two measures, one per method that found it. `keywords`
is BM25, the words you typed, as a fraction of the best keyword match in
this collection; `meaning` is the cosine between the embeddings of the query
and the passage. A hit found by only one method shows only that one. See
[How meaning is graded](#how-meaning-is-graded) below.

`id=` and `chunk=` are the coordinates you pass to `read`. The line under
them is the passage's `kennis://` link: `kennis open` with it shows the
passage in the kennis window, and so does clicking it, once `kennis link
register` has made the desktop open such links (see
[Cite a passage and open it](cite-and-open.md)). A hit in a project's context
has no link, because its handle is already the file's path.

## Scopes: the corpus and this project

`kennis search` looks in two places, and the selector names both:

| scope | what it is |
|---|---|
| `literature`, `docs`, `notes` | the corpus, which is machine-global |
| `context` | this project's `.context/` bundle, found by walking up from where you are |
| `annotations` | the comments you wrote on passages of the others ([Tag passages](tag-passages.md#search-your-comments)) |
| `all` | the default: every one of them that has an index, unless you have narrowed it (below) |

```
kennis search "query"                             # every scope (the default)
kennis search "query" --collection context        # this project only
kennis search "query" --collection notes,context  # comma-separated
```

**What a default search covers, and in what order, is yours to set.**

```
kennis config set retrieval.default_collections "literature notes"
```

A search with no `--collection` then covers the literature and your notes,
in that order, and says which scopes it left out. A scope left out is still
searched when you name it. Every search shows its groups in the order the
setting lists them, with any scope not listed after those. The same setting
decides what the window's search and an agent's `["all"]` cover. The order
is yours and is never a ranking: kennis does not compare one collection's
hits with another's.

**A scope you name is a promise; a scope you did not is not.** Asking for
`context` outside a project is an error. A default sweep outside a project
simply does not mention it, and the same goes for a machine with no corpus -
so `kennis search` works inside a project before `kennis corpus init` has
ever been run.

A scope that exists and has no index is reported, with the command that
builds it. A scope that does not exist, or that holds nothing, is not: an
empty collection is skipped by `kennis corpus index` itself, so naming that
command would change nothing.

**A context hit is addressed by path, not by an identifier.** There is no
`kennis read` for a bundle file - it is a file in your own project, so the
handle line gives you `path=.context/...` and you open it with your own
tools. See [Project knowledge](../how-to/project-context.md).

## Results are grouped by collection

Each scope gets its own group, its own ranking, and its own line saying
what scale each of its measures is on.

That line matters. `keywords` is always **relative to the collection's own
best match**, so its top hit is `very high` by construction; `meaning` is an
**absolute cosine** for a model kennis has measured, and is graded against
unrelated questions for any other. A project bundle is searched by keywords
alone unless `retrieval.context_method` says otherwise. Hits from different collections are therefore on different scales, and
printing them in one ranked column would state a comparison kennis cannot
make - see [How retrieval works](../explanation/retrieval.md).

Two consequences:

- **`-k` applies per scope**, so `-k 5` on a three-collection corpus plus a
  project bundle can return up to twenty hits. Each group is a complete
  answer from its source rather than a truncated share of a blend, which is
  why the default is 3 rather than the 5 it was when one merged list was
  truncated globally.
- **Groups run in a fixed order** - context, literature, docs, notes - not
  best first. Ordering them by quality would reintroduce the comparison the
  grouping exists to avoid. The summary line tells you where the hits are.
  Context comes first because it is the nearest scope: one project rather
  than the whole machine. That is a fact about where knowledge lives, not a
  claim about which hit is better.

A collection that matched nothing gets no group.

### How meaning is graded

A cosine means something only on its embedding model's scale, and models
differ widely: an unrelated question reaches 0.6 with `BAAI/bge-small-en-v1.5`
and 0.2 with `text-embedding-3-large`. kennis has measured two models, those
two, and grades their meaning in five levels from `very low` to `very high`.

For any other model it grades against unrelated questions instead. Twenty
fixed questions on everyday subjects (bread, football, knitting and so on)
are embedded with the index's model, and each one's best cosine in the
collection is noted. A hit closer than the second highest of those reads
`meaning: above unrelated`; otherwise `meaning: unrelated`. The group's line
then says the meaning is graded "against unrelated questions". These are
embedded once each time the kennis service starts, one request per model.

Two levels are all such a reference can tell apart: how much closer than
unrelated a hit is needs real questions measured on the model, which kennis
has done only for the two above. `--scores raw` shows the cosine itself.

### Narrow it

```
kennis search "query" --collection literature   # one scope
kennis search "query" --group 'physics/*'       # one group, shell-style
kennis search "query" --project stimela         # docs only: by project
kennis search "query" --version 2.12            # docs only: another version
kennis search "query" --tag calibration        # only what is tagged calibration
kennis search "query" --owner user             # only your own, no pack's
kennis search "query" --owner pack:boepie      # only one pack's
kennis search "query" -k 20                     # more hits
```

`docs` searches each project's current version unless `--version` names
others: `2.12` for every project holding it, `pydantic=2.12` for one
project's, or `all`. It can be given more than once. See
[Add a documentation site](add-a-documentation-site.md#which-version-a-search-uses).

Quote a group pattern. Your shell expands an unquoted `*` before kennis sees
it.

`--tag` keeps only the documents and passages carrying that tag, without
changing their order; given more than once, only those carrying every tag.
See [Tag passages and documents](tag-passages.md).

`--owner` keeps only what one owner owns: `user` for your own documents,
or `pack:<id>` for those an installed pack supplied, such as the notes it
files under `notes/<pack id>/`. It goes by the document's `owner`, not by
its folder, so a pack's top-level notes are included and your own notes
filed in a folder of the same name are not. Given more than once, what
any of them owns. The window offers the same choice beside the search box
once a pack owns a document, and an agent passes it as `owners`.

### Change what is shown

```
kennis search "query" --snippet none    # headlines only
kennis search "query" --snippet full    # the whole chunk
kennis search "query" --scores raw      # rrf, bm25 and cosine numbers
kennis search "query" --scores none     # no relevance column
```

To change what every search shows, on the command line and to an agent, set
`retrieval.scores` to `human`, `raw` or `none`:

```
kennis config set retrieval.scores raw
```

`--scores` still overrides it for one search. The window always draws levels.

### Change how it searches

```
kennis search "query" --mode hybrid   # both legs, the default
kennis search "query" --mode dense    # meaning only
kennis search "query" --mode bm25     # words only, needs no model
```

`--mode` does not apply to `context`. A bundle's index is BM25-only by
design - a dense one would turn `kennis context init` from an offline
scaffold into a model download - so a context group is always a lexical
search and its heading says the band is relative.

## Read

`read` takes anything that names the document - the identifier, the title,
the filename with or without `.md`, a citekey, an arXiv identifier or DOI, or
a docs page's `project/page`:

```
kennis read yusk5agyfk
kennis read "Recipe variable assignments.md"
kennis read stimela/fundamentals/variables
```

The same resolution `corpus remove` and `corpus move` use, so a handle that
works for one works for all of them.

### Read a passage

A search hit gives you `chunk=3`. To read around it:

```
kennis read yusk5agyfk --chunks 2:5
```

`--chunks` is a python slice over the document's own chunks:

| you write | you get |
|---|---|
| `3` | that one chunk |
| `0:3` | the first three |
| `2:` | from the third to the end |
| `:3` | the same as `0:3` |
| `-1` | the last |

There is no step, because a passage that is not contiguous is not a passage.

!!! note "Why an option and not `read x[0:3]`"
    `[` and `]` are glob characters. Your shell rewrites an unquoted bracket
    expression against whatever files happen to be in the working directory,
    silently, and differently from one directory to the next. `read
    abc123[0:3]` becomes `read abc1230` if a file named that exists.

### Reading does not need an index

Without `--chunks`, the document is read from the corpus, so a document that
has never been indexed is still readable. With `--chunks`, the passage is
stitched out of the index - so that form, and only that form, needs
`kennis corpus index` to have run.

### Piping

One output contract either way: **stdout is the text, stderr is the
provenance.**

```
kennis read yusk5agyfk > paper.md          # just the markdown
kennis read yusk5agyfk --chunks 3 | less   # just the passage
```

Colour is dropped when stdout is not a terminal, and no line is padded or
re-wrapped, so a redirect gives you the document byte for byte.

Read only the YAML frontmatter, without the body:

```
kennis read yusk5agyfk --frontmatter
```
