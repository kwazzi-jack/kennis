# Add documents

`kennis corpus add` takes files, directories or URLs, and writes them into
exactly one collection. There is no "add to all three" - where a document
belongs is a decision, not a default.

```text
kennis corpus add <sources>... --collection <literature|docs|notes>
```

The three shorthands `-l`, `-d` and `-n` mean the same as
`--collection literature|docs|notes`.

## A paper

```
kennis corpus add paper.pdf -l
```

PDF, DOCX, PPTX and XLSX are converted to markdown first. See
[Conversion](#conversion) below.

If you know the paper's identifier, supply it rather than letting kennis
infer one. It decides the document's own identifier, so getting it right
matters:

```
kennis corpus add paper.pdf -l --identifier arxiv:1101.1764
kennis corpus add paper.pdf -l --identifier 10.1088/0004-637X/728/1/27
```

To fetch by identifier without a local file:

```
kennis corpus add arxiv:1101.1764 -l
```

A citekey is derived from the paper's first author, title and year, which
arXiv gives for an arXiv identifier and the DOI's registry for a DOI, asked
through doi.org once the paper's text is in hand. Override a derived
citekey with `--citekey`, and a detected title with `--title`.

### A paper with no published identifier

A draft, a proposal or a report that has no arXiv identifier, DOI or
bibcode is given one of your own: `local:` and a name in lowercase letters
and digits joined by hyphens. Nothing outside kennis describes such a
paper, so give its title and its entry type too:

```
kennis corpus add proposal.pdf -l --identifier local:welman-phd-proposal \
  --title "PhD proposal" --entry-type unpublished
```

Adding the same `local:` name again is the same paper, whatever its text,
and is reported as unchanged. `kennis read local:welman-phd-proposal`
finds it by that name. In the window, choose **Add from: PDF** on the
Paper tab and write the `local:` name as its identifier.

### Entry types

Every paper records what it is, in biblatex's entry types - `article`,
`inproceedings`, `book`, `incollection`, `thesis`, `report`, `online`,
`misc`, `unpublished` and the rest of biblatex's list - so that a citation
can say so. Unless you give one, it is taken from the paper's source, in
this order: its `.bib` entry's own type; the DOI registry's; `online` for
an arXiv paper with neither. Give `--entry-type` to set or correct it (the
window's Paper tab has the same choice). BibTeX's names are refused with
biblatex's name for them: `phdthesis` is `thesis`.

### A paper kennis may not fetch

A paper with no copy kennis may fetch - behind a publisher, or an arXiv
paper arXiv has no rendering of - is refused, with its page named. On a
terminal, `corpus add` then asks for each one: follow the page, download the
paper through your institution's access if you have it, and give the path
(Tab completes it). Enter skips that paper; Ctrl-C skips the rest. The file
is added as `corpus add <file> -l --identifier <its identifier>` would add
it. A pipe or a script is never asked, and the refusal says the same thing
in words.

kennis asks arXiv only what its `robots.txt` files allow, as often as they
ask. On 2026-10-18 `arxiv.org` asked for 15 seconds between requests and
`export.arxiv.org`, arXiv's API, allowed none, so a paper's title, authors
and year come from its abstract page and its text from arXiv's HTML
rendering: two requests, about half a minute a paper. kennis reads the
files rather than these figures, so it follows them when they change.

## A note

```
kennis corpus add meeting.md -n
```

A note keeps the filename it arrived with. To write one directly instead of
adding a file, use [`kennis remember`](#write-a-note-directly).

### A web page

```
kennis corpus add https://example.org/wiki/spaces/OBS/pages/1234 -n
```

kennis reads a page through whatever its platform publishes for programs,
and otherwise takes the page's article without the site around it:

| The page | What kennis reads |
|---|---|
| Confluence, Cloud or self-hosted | the page's body through Confluence's REST API, every figure at its attachment address; a page that only lists its child pages is listed as an index, with a warning |
| MediaWiki, such as Wikipedia | the article through the wiki's API, with formulas as TeX |
| A file on GitHub, GitLab, Gitea or Forgejo | the raw file, not the page around it |
| A landing page for one document (a DOI's, a repository's, a journal's) | the document it links to; the note keeps the landing page's address |
| Any other page | its article, found by [trafilatura](https://trafilatura.readthedocs.io/), or the whole page when no article is found |

Each platform is recognised by the shape of its addresses or by what its
pages say about themselves, so a wiki or a GitLab on your own institution's
host is read like the public one. A note records which of these read it
and the version of the API or library used, as `source.reader` and
`source.reader_version` in its frontmatter.

Relative links and figures in the page are written as full addresses.

When a note looks like less than the page - the text of a cookie banner,
figures the page draws with JavaScript, or a contents list naming sections
the note lacks - the add says so with a warning. A page that is only a
JavaScript application, with no text without it, is refused: save it from
a browser and add the file instead.

## A documentation site

```
kennis corpus add -d https://stimela.readthedocs.io/en/latest/
```

kennis reads the site's own page list, or follows its links when it has
none, and saves each page under a project named from the site, here
`stimela`. The address decides which pages are taken: only those inside its
folder. [Add a documentation site](add-a-documentation-site.md) explains
choosing the address and the project, what is kept from each page, adding
a site again, and what kennis does to stay within what a site permits.

## A directory

```
kennis corpus add ~/papers/ -l
```

Every readable file in it, converted as needed.

## Grouping

`--group` files documents into a subdirectory of the collection:

```
kennis corpus add paper.pdf -l --group radio-astronomy
```

Groups are ordinary directories and can nest: `--group radio/calibration`
files the paper in `calibration`, inside `radio`, and creates both if they are
not there. They are what `--group` filters on at search time. The window
draws them nested, and its Group fields offer every level already held.

## Keeping the source

By default kennis keeps the markdown and discards the source bytes. To keep
both:

```
kennis corpus add paper.pdf -l --keep-original
```

Or set `corpus.keep_original = true` to make it the default. In the
window, the Paper and Files tabs have a "Keep the original file" box, ticked
when the setting is on, which decides for that add.

## Figures

A PDF, DOCX, PPTX or XLSX converted by mineru keeps the images its text
links. Each is stored beside the document, which is then a directory:

```
literature/calibration/CubiCal - Kenyon et al - 2018/
    content.md
    10dad6eefa5d7f82.jpg
    a6f82d4c0ffe226c.jpg
```

An image is named by its own content, and `content.md` links it by that
name. A document that links no image stays a single `.md` file.

Only what the text links is kept. A converter also writes an image for each
equation and table it reads, which nothing refers to: for one paper mineru
wrote 129 image files and the text linked 5.

Three limits, as of this version:

- The window draws a kept image on the document's page and in a search
  result's passage. A figure link with no image beside it shows a
  placeholder.
- A document converted before images were kept holds its figure links and
  not the images.
- Only mineru's images are kept. A paper read from arXiv's HTML keeps the
  address of each figure and not the file; the window loads those when you
  ask, or without asking for a site named in `figures.trusted_hosts` (see
  [Use the window](the-interface.md)), and an agent is given one only from
  such a site. Such figures need a network
  connection and are not in a backup. datalab's images are not kept.

## Conversion

Anything that is not already markdown or plain text goes through a converter.

**mineru** is the default. It runs locally, costs nothing, and is installed
with kennis.

**datalab** is hosted. It is chosen only by setting `conversion.backend` **and**
supplying an API key, because sending a document to a third party is never
something kennis does by default. See
[Keep credentials out of the config](credentials.md).

## Write a note directly

```
kennis remember "Cosine cuts only mean anything per-model."
kennis remember --from draft.md --title "Retrieval notes"
```

`remember` writes into `notes` and updates the notes index in the same
command - **once an index exists**. Before the first `kennis corpus index`
there is nothing to update, and it says `not indexed` and tells you so. Pass
`--no-index` to skip the update when adding several in a row.

## Then index

Adding a document does not make it searchable. Indexing does:

```
kennis corpus index                        # all three collections
kennis corpus index --collection docs      # just one
```

The first dense index downloads the embedding model - about 65 MB for the
default - and kennis prints a line saying so before it starts.

Reading does **not** require an index:

```
kennis read <handle>              # works on an unindexed document
kennis read <handle> --chunks 3   # needs the index, since chunks live there
```
