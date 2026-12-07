# How retrieval works

A search runs two independent legs over a collection and fuses their
rankings. This page explains why it is built that way, and why the relevance
level you see is trustworthy in one case and only comparative in another.

## Two legs

A document is split into chunks of about 1500 characters, overlapping by 200
(`chunking.size` and `chunking.overlap`). A chunk is the unit that is
searched and the unit that is returned, because a whole document is usually
too large to be an answer.

### How a document is cut

The cut follows the document's structure. A heading, a paragraph, a list, a
table, a code block, display maths and a quotation are each one *block*, and
neighbouring blocks are joined into one chunk while they fit in
`chunking.size`. A paragraph longer than that is cut by a sliding window that
ends on a space, overlapping by `chunking.overlap`.

Any other block is kept whole up to the **ceiling**, twice `chunking.size`
(3000 characters by default), because half a table or half an equation is
of no use to a reader or a model. Past the ceiling a block is split at its own
boundaries: a list between its items, a table between its rows, code and
maths between their lines. Only a single line longer than the ceiling is cut
by the window. So no chunk is ever longer than the ceiling, and nothing in a
document is left out of every chunk.

A piece from the middle of a long table or code block is shown on its own,
without the table's header or the block's opening line.

Each chunk is indexed twice:

**BM25**, a lexical ranking function. It scores a chunk by the query's terms
appearing in it, weighted so that a rare term counts for more than a common
one and a long chunk is not rewarded for length alone. It finds a chunk that
uses your words. It cannot find one that uses different words for the same
thing.

**Dense retrieval**, over embeddings. Each chunk is mapped to a vector by an
embedding model, the query is mapped by the same model, and chunks are ranked
by cosine similarity. It finds a chunk that means what you asked, including
one sharing none of your vocabulary. It can also confidently return something
merely topically adjacent.

The two fail in different directions, which is the reason for having both.

## One fusion

The legs produce two rankings, and their scores are not comparable - a BM25
score is unbounded and depends on the corpus, a cosine lies in a fixed range.
Adding them would mean inventing an exchange rate.

kennis uses **reciprocal rank fusion**, which discards the scores and keeps
only the positions:

```
score = sum over legs of  1 / (k + rank)
```

with `k = 60`, fixed rather than a setting, and `rank` counted from 1. A chunk ranked
first by one leg and not at all by the other scores `1/61`. A chunk ranked
third by both scores `2/63`, and so beats it. Agreement between two methods
that fail differently is the signal.

Each leg contributes its top 50 candidates before fusion.

## Why the relevance level is not the score

This is the part worth understanding, because it determines how much to
trust what you are shown.

`kennis search` prints a level - `very high` down to `very low` - and there
are three different things it can mean.

### Banding the fusion score would be meaningless

The fused score is a function of **rank alone**. It contains no information
about how well anything matched. Banding it would restate the ordering the
numbered list already shows, and would label the first hit of a search that
matched nothing `very high` for the sole reason that it was first. kennis
never does this.

### The cosine band is absolute, and measured

A cosine similarity has a meaning independent of the query, but only for the
model that produced it, and models differ widely: an unrelated question
reaches about 0.6 with `BAAI/bge-small-en-v1.5` and about 0.2 with
`text-embedding-3-large`. kennis has measured those two, and their cuts are:

| level | `BAAI/bge-small-en-v1.5` (the default) | `text-embedding-3-large` |
|---|---|---|
| very high | 0.80 and above | 0.65 and above |
| high | 0.72 to 0.80 | 0.55 to 0.65 |
| medium | 0.64 to 0.72 | 0.45 to 0.55 |
| low | 0.56 to 0.64 | 0.30 to 0.45 |
| very low | below 0.56 | below 0.30 |

The default model's were measured rather than chosen: nine queries against a real corpus of
243 chunks, five of them genuine questions and four deliberate nonsense. The
genuine queries' best hits fell between 0.765 and 0.816; the nonsense
queries' best hits fell between 0.567 and 0.607. Nothing landed in between,
and the cuts sit in that gap.

Because the scale is absolute, `high` means the same thing for every query.
A search where everything comes back `very low` is telling you the corpus
does not contain the answer - which a relative scale could never say.

### The keywords band is relative, and says so

The lexical leg's band - reported as `keywords`, in both the command line and
the window - has no absolute scale. kennis bands each hit as a fraction of the
same query's best match in the same collection, at 0.8, 0.6, 0.4 and 0.2, and
the line above each group reads `keywords as a fraction of the best match
here`, because the top hit is `very high` by construction. Where the meaning
leg also ran, both bands are shown, each labelled, and each on its own scale.

### An unmeasured model gets two levels, against unrelated questions

kennis has measured two models: `BAAI/bge-small-en-v1.5` and OpenAI's
`text-embedding-3-large`. For any other, inventing five cuts for an unknown
scale is precisely the failure the other two cases are built to avoid, so
kennis grades against a reference it can measure on the spot instead.
Twenty fixed questions on everyday subjects are embedded with the index's
model, each one's best cosine in the collection is taken, and the second
highest of those twenty is the reference. A hit above it reads
`meaning: above unrelated`, and one at or below it `meaning: unrelated`; the
line above the group says the meaning is graded "against unrelated
questions".

The second highest rather than the highest because kennis knows nothing
about the corpus's subject, so one of the twenty may touch it, and an
unrelated question then has about a one-in-ten chance of passing the
reference by accident. Two levels are all such a reference can tell apart.
The hits are ranked as for any model.

### A query is sent with the prompt its model expects

Some embedding models are trained to read a query written differently from
a document. Qwen3-Embedding is one: a query reads
`Instruct: Given a search query, retrieve relevant passages that answer the
query` followed by `Query:` and the query, and a document is plain text.
kennis adds that prompt wherever it embeds a query - a search's meaning leg
and the twenty unrelated questions above - and never to a chunk, so
choosing such a model needs no different index. The prompt names no
subject, because kennis knows nothing about what a corpus holds.

Only models whose documents take no prompt are handled so far. A model
trained with a document prompt as well, such as embeddinggemma or nomic's,
is sent plain text on both sides.

Use `--scores raw` to see the underlying numbers in any case:

```
kennis search "your query" --scores raw
```

## Choosing a method

```
kennis search "query" --mode hybrid   # both legs, the default
kennis search "query" --mode dense    # meaning only
kennis search "query" --mode bm25     # words only, no model needed
```

`hybrid` falls back to `bm25` against a lexical-only index rather than
failing.
