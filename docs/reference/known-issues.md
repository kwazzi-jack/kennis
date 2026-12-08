# Known issues

Problems seen while kennis was built and used that are not fixed yet, or
that kennis cannot fix because they come from a tool or a service it
depends on. Each says what you will see, why, and what you can do. The
window links here where one of them shows itself.

## Figures

### A figure missing from arXiv's HTML version {#arxiv-missing-figures}

**What you see.** In a paper added from arXiv, a grey box with a
crossed-out picture where a figure should be, marked "Missing from
arXiv's HTML". The figure's caption is still there.

**Why.** kennis reads an arXiv paper from arXiv's own HTML rendering of
it. arXiv makes that rendering from the paper's LaTeX, and when it cannot
convert a figure it leaves an empty image in its place. There is no image
for kennis, or anyone, to load. kennis never asks arXiv for it, and an
agent's `figure` request for it is refused.

**What you can do.** The figure is in the paper's PDF: open the paper's
page on arXiv and read it there. Fetching the missing figures from the PDF
is a possible future change.

### Figures from arXiv are addresses, not files {#arxiv-figure-addresses}

**What you see.** A paper added from arXiv's HTML shows its figures only
after you choose to load them, or at once for a host named in
`figures.trusted_hosts`. They need a network connection, and they are not
in a backup.

**Why.** kennis keeps each figure's address on arxiv.org rather than a
copy, because downloading every figure at add time would take minutes per
paper at the pace arXiv asks for, and loading one tells arxiv.org which
paper you are reading. See [Use the window](../how-to/the-interface.md).

### Figures in papers converted before v0.15.0 {#figures-before-kept}

**What you see.** A placeholder, "figure not kept by the conversion", in a
paper converted from a PDF by an older kennis.

**Why.** Before v0.15.0 a conversion kept the text's links to its figures
but not the images. Removing the paper and adding it again converts it
afresh and keeps them.

### datalab's figures are not kept {#datalab-figures}

**What you see.** A paper converted by the hosted datalab converter has
figure placeholders where MinerU would have kept the images.

**Why.** kennis does not yet ask datalab for the images. MinerU, the
default converter, keeps them.

### Kept figures grow the corpus {#figures-grow-the-corpus}

A converted paper's figures are stored in the corpus's git history beside
its text. Images are far larger than text (a median of about 1.3 MB of
images against 73 kB of text per paper, measured on one corpus of 64
papers), and git keeps every version, so the repository and every backup
grow with each paper. Storing images outside git is a possible future
change.

## Conversion

### A conversion on the GPU can fail on a very large document {#gpu-conversion-failure}

**What you see.** Converting a textbook-sized PDF fails after a long run
with an error naming `WebGPU` and an invalid buffer.

**Why.** MinerU runs its models through ONNX Runtime's WebGPU support
when `conversion.device` is `auto` and a GPU is present. On a long
document, with other programs holding much of the GPU's memory, that run
can fail. It is MinerU's and ONNX Runtime's, not kennis's, and it is rare
for documents of ordinary length.

**What you can do.** Close programs that use the GPU and add the document
again, or convert it on the CPU for that add alone (slower, but it does
not fail this way). When the failure names the graphics card, kennis
offers the second: the window draws a **Convert again on the CPU** button
beside the refusal, and the command line prints the command, such as

```console
$ kennis corpus add --collection literature --device cpu Thompson.pdf
```

`--device` applies to that add only; `conversion.device` is left as it is,
because the failure depends on what else holds the GPU at the time.

### Faults in the converted text {#conversion-text-faults}

MinerU sometimes reads a character as the Unicode replacement character,
splits a number ("1 940s"), marks a whole body of text as bold, or writes
a formula that KaTeX cannot draw (a repeated `\tag`, a bare `&`). The
window shows such a formula's source instead of drawing it. kennis
corrects only one of MinerU's maths artefacts, an empty
`\begin{array}[]`; anything else is left as the converter wrote it, so
that kennis never changes what a paper says.

### A converted paper has no page numbers {#no-page-numbers}

A conversion keeps a paper's section, figure, table and equation numbers,
but not its page breaks, so a citation cannot name a page.

### A retry within a day reuses the earlier conversion {#kept-conversions}

A failed add keeps its conversion for a day, so a retry does not convert
again. Changing `conversion.repair_ligatures` in between does not cause a
fresh conversion; wait a day, or change the file.

### Lists in papers added from arXiv's HTML by an older kennis {#doubled-list-markers}

Some lists show two markers per item ("- -" or "1. 1."). Newer kennis
writes one; a paper added before the fix keeps them until it is added
again.

## Search

### Only some embedding models are graded {#ungraded-models}

**What you see.** A hit shows `keywords: ...` and no `meaning: ...`
level.

**Why.** A meaning level is a cosine similarity read against cuts
measured for one model, and they are measured for
`BAAI/bge-small-en-v1.5` and `text-embedding-3-large` only. With any other
model the meaning search still runs and still affects the order; only its
level is not shown. `kennis search --scores raw` prints the number.

### A question about nothing in the corpus still returns hits {#unrelated-queries}

A search always answers with its nearest passages, even when none is
about the question, and their meaning level can read medium. Judge a hit
by what it says. A calibration measured on your own corpus is a possible
future change.

### A search's first read of an index is slow, or holds memory {#search-memory}

Reading a collection's index is most of what a search costs: on one corpus
of about 12,000 passages, a little over a second for all three
collections, nearly all of it reading the passages' text; held in memory,
the same indexes took about 250 MB. `retrieval.index_memory` chooses
between the two. `adaptive`, the default, keeps each index from its first
search until `retrieval.adaptive_minutes` (5) pass without one, so only
the first search of a session waits; `performance` keeps every index
while kennis runs; `efficient` reads them for every search. On Linux kennis
returns the memory of a freed index to the system; some of it stays with
the process all the same (about 110 MB of the 250 MB on that corpus).
With a local embedding model, the model is in memory too, held by
fastembed in kennis or by ollama in its own process. See
[GitHub issue 9](https://github.com/kwazzi-jack/kennis/issues/9).

### Builds for a model no longer used stay in the index {#old-index-builds}

Changing the embedding model leaves the old model's index builds on disk;
nothing removes them yet.

### Comments are matched by their words only {#comments-by-words}

Searching annotations' comments matches words, not meaning.

## The window

### A selection that cannot be annotated {#unmatched-selection}

**What you see.** "could not be matched" when annotating a selection.

**Why.** A selection arrives as the text the page shows and is matched
against the document's markdown by its words. Two cases differ between
them: an HTML entity (the markdown holds `&alpha;` where the page shows
the letter), and a footnote (the markdown holds `[^1]` where the page
shows a raised 1, and the footnote's own text is stored elsewhere). kennis
says so rather than guessing. Selecting a little less usually works.

### An annotation with two tags shows one colour {#one-tag-colour}

A highlight is drawn in its first tag's colour; the others are shown as
chips.

### A moved document is unindexed until the next index {#moved-documents}

The index knows a document by its place, so a moved document is marked
`U` until `kennis corpus index` runs. Index this collection is in the same
menu.

### A removed document can leave an empty group {#empty-groups}

Removing the last document of a group leaves its folder. Only a pack's
removals tidy empty groups away.

## Adding

### A `**` pattern includes hidden folders {#hidden-folders}

`kennis corpus add -n vault` skips hidden folders such as `.obsidian`,
but `kennis corpus add -n 'vault/**/*.md'` includes them. Add the folder
rather than a pattern.

## Platforms

### `kennis://` links on macOS {#macos-links}

On macOS kennis cannot register `kennis://` links yet: only an installed
application can claim a scheme there. See
[GitHub issue 8](https://github.com/kwazzi-jack/kennis/issues/8).

### Windows {#windows}

kennis is developed and used on Linux. CI runs the tests on Windows, but
expect far more problems there.
