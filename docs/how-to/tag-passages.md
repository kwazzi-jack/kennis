# Tag passages and documents

A tag is a short name you put on a whole document or on one passage of it,
such as `calibration` or `to-cite`. A tagged passage works as a bookmark:
`kennis tags` lists what you gathered under each tag, with the link that
opens each passage, ready to cite.

## In the window

Each result has two buttons at the right of its head, **Open at this
passage** (the document with the passage marked) and **Copy passage with
citation**, and a **...** button for its menu. Right-click the head for the
same menu. It holds:

- **Open at this passage**;
- **Tag this passage**, a dialog for its tags and a comment (below);
- **Copy passage with citation**, which puts the passage's words on the
  clipboard in quotation marks, followed by the in-text citation your
  citation style writes, with its section or page where kennis knows it:
  "The gains were solved for per antenna ..." (Smirnov and Tasse, 2011,
  sec. 2.2). The whole passage is copied, so you shorten it where you
  quote it. It needs the browser's clipboard, and is not shown without a
  script.

The tag dialog lists the tags you already use, each in its colour with
how many passages and documents carry it: tick the ones you want. Type a
new tag in the field above the list, or several separated by commas. As
you type, the list keeps the tags whose names hold what you typed, and the
dialog says which names are new and offers a colour for them; a name kennis
cannot take, such as one with a space, is refused there with the reason.
The comment box holds the passage's comment, if it has one, so you see what
saving would replace.

A result shows the tags on its passage under its title, and the tags on
its whole document with a dashed border. A tagged passage's tab is drawn
in its first tag's colour.

A document's details have **Copy reference**, its full entry in your
citation style, beside the citekey's **Copy**, and **Tag this document**, and list the tags on it,
whole or on a passage, each with a button that removes it. In the text, a
tagged passage has its tags at the right of its first line.

The pane lists every tag with how much it holds. A tag's page shows each
passage and document it carries as a card, like a search result: its
title, its link and its words, tables and maths drawn as in the document,
with **Open** and a button that removes the tag at the right of its head, and the
rest in its menu. Anything that needs attention, such as a detached
passage, says so on its card. **Search within this tag** runs the
search box kept to the tag until you choose **Show everything**.

## Annotate a selection in a document

In a document's page, select any words of the text: a phrase, a sentence,
or a stretch running into the next paragraph. A small bar appears above
the selection with **Annotate** and **Copy**. **Annotate** opens a dialog
quoting what you selected, where you give it tags, a comment, or both, and
**Save**; it lists your tags to tick as the tag dialog does. **Copy** puts
the words on the clipboard, with any maths as its TeX.

The words you annotated are underlined and shaded in the text, and the
document's details list every annotation in the order of the text, with its
tags and comment. Click the shaded words, or an annotation's **Edit** in the
details, to change its tags or comment or to **Delete** it. Emptying both
the tags and the comment removes the annotation too.

A selection can cross emphasis, links and maths. kennis keeps what you
selected as the document's own text, with the maths as its TeX, and finds
it again by its words if the document changes, as it finds a tagged passage.
When the words are no longer in the document, the details list the
annotation with a warning, and it is drawn nowhere in the text. Its
**Edit** still opens it, so you can delete it or keep its comment.

An annotation in a project's file is kept in that project's
`.context/annotations.json`, and one in the corpus in the corpus's. A tag
on an annotation is a tag like any other: it is listed on the tag's page,
and a search kept to the tag finds the passages it covers.

Annotating needs the browser's scripts. Changing or deleting an annotation
from its **Edit** works without them.

## Search your comments

Comments are searched as a scope of their own, `annotations`, apart from
the documents they are written on, so a comment never changes how a
document ranks:

```text
kennis search "solver interval" --collection annotations
```

Each hit names the document, quotes the words the annotation selects, and
gives the comment, with a link that opens the document at those words. Its
handle ends `annotation=<id>`, which `kennis untag` takes. In the window,
choose **annotations** beside the search box; a hit's menu offers to edit
the annotation. An agent searches them by naming `annotations`.

Comments are matched by their words alone, never by meaning, and only an
annotation with a comment is found this way; `--tag` finds the rest. A
default search covers your comments when `retrieval.default_collections`
lists `annotations`, which it does unless your configuration file was
written before kennis offered it: then the search says it left them out,
and `kennis config set retrieval.default_collections "context literature
docs notes annotations"` adds them.

## Colours

Every tag is drawn in one of eight colours: red, orange, yellow, green,
teal, blue, purple or pink. Unless you choose one, the colour is derived
from the tag's name, so a tag keeps its colour wherever it appears. The
name is always written beside the colour, because some of these colours
look alike to people with red-green colour blindness.

Choose a colour on the tag's page, or from the command line:

```text
kennis tag calibration --colour teal
kennis tag calibration --colour '#1f5fd1'  # any colour, as a hex code
kennis tag calibration --colour auto       # back to the colour from its name
```

A colour of your own is chosen on the tag's page with **Your own**, or
given as a hex code (quoted, because a shell reads `#` as the start of a
comment). The window keeps its hue and makes it lighter on the dark theme
or darker on the light one only as far as it takes to be seen against the
page, so a pale yellow is drawn as a darker yellow on a white page. The
file keeps the colour exactly as you chose it.

The colour derived from a name comes from a checksum of the name's letters,
not from what the name means, so `calibration` and `calibrations` are not
given similar colours.

A chosen colour is kept in the same `annotations.json` as the tag. The command
line prints tag names in one colour whatever you choose, because a
terminal's colours depend on its theme.

## Tag a search hit from the command line

Name the passage as a search prints it, or by its link:

```text
kennis tag calibration id=k7f2a9c1x0 chunk=14
kennis tag calibration kennis://open/k7f2a9c1x0/14
```

Leave out the chunk to tag the whole document; any handle `kennis read`
takes will do, such as a citekey:

```text
kennis tag to-read smirnov2011
```

Give the passage a comment as you tag it with `--comment`; it replaces the
passage's comment, an empty one clears it, and without the option a comment
is left as it is:

```text
kennis tag to-check id=k7f2a9c1x0 chunk=14 --comment "Check the sign of eq. 4"
```

Give several tags at once with commas, and several passages at once:

```text
kennis tag calibration,to-cite id=k7f2a9c1x0 chunk=14 id=p3m8q2z0rt chunk=2
```

If any passage cannot be found, nothing is tagged and each problem is named,
so you fix the command once and run it again.

## Tag names

A tag is one word: no spaces and no commas, because those separate tags as
you type them. Join words with a hyphen (`phase-calibration`). Tags are
folded to lowercase, so `Calibration` and `calibration` are the same tag. A
`/` is an ordinary character: `thesis/ch3` is a tag of its own and is not
inside `thesis`.

## See what is tagged

```text
kennis tags                # every tag and how many targets it has
kennis tags calibration    # each target, its link and its opening words
```

## For an agent

An agent connected through `kennis serve` can tag and untag with the `tag`
tool when you ask it to, search within tags with the `tags` argument of
the `search` tool, and see the tags in use in `list_corpus`. See
[Serve an agent](serve-an-agent.md#what-tag-will-and-will-not-do).

## Search by tag

```text
kennis search "gain solutions" --tag calibration
kennis search "gain solutions" --tag calibration --tag to-cite
```

`--tag` keeps only what the tag names: every passage of a tagged document,
and a tagged passage where it is now. It does not change the order of the
results, and with several tags only what carries all of them is kept. A
tag that nothing carries is refused, so a misspelt tag is not mistaken for
a search with no results.

Each passage it keeps shows the words the tag is on: the command line and
an agent are given those words as the passage's snippet, and the window
opens the passage at them and highlights them, as the document's page
does. A passage kept because its whole document is tagged is shown as any
other.

## Remove a tag

```text
kennis untag calibration id=k7f2a9c1x0 chunk=14
```

A chunk loses the tag from everything tagged on it, including a passage
that runs on into the next chunk, so a search hit that shows a tag can
always have it removed. A tag `kennis tags` lists as detached is removed by
the command it prints, which names the annotation by its id:

```text
kennis untag calibration annotation=6434d594
```

## When a passage changes

kennis finds a tagged passage again by its words, not only by its chunk
number, because chunk numbers change when a document is edited, a docs page
is refreshed or kennis chunks text differently. If the words are still in
the document, the tag follows them, and `kennis tags` prints the passage's
link where it is now.

If the words are gone, the tag is listed as **detached**. kennis does not
move it to a nearby passage or widen it to the whole document, because a
bookmark that moved without telling you would point you at text you did not
choose. `kennis tags` prints the `kennis untag` command that removes it,
naming it by its id since it has no passage left to name; tag the passage
you want instead.

A tag on a document that is not in an index is listed as not checked, since
there is nothing to compare the words with. `kennis corpus index` (or
`kennis context index` in a project) resolves it.

## Where tags are kept

- Tags on the corpus are in `annotations.json` at the corpus root. kennis
  commits every change to it, so it has history and is included in
  backups.
- Tags on a project's `.context/` files are in
  `.context/annotations.json`. kennis writes it and leaves it for you to
  commit with the project, so the project's collaborators see the same
  tags.

Each file is a list of annotations: a selection of a document's text, or
the whole document, with the tags on it and a comment if it has one. A selection is kept as its words
(`exact`), a few dozen characters either side of it (`prefix` and
`suffix`), and where it was last found (`start` and `end`). The words are
what find it again; the positions are rewritten to where the words are now
whenever the file's tags change. No chunk number is kept: which chunks of
an index carry a tag is worked out for each index build and kept beside
that build, so rebuilding an index never changes the file. Chosen colours
are under
`colours`. The file is JSON, written with sorted keys so a change shows as
a small diff, and can be edited by hand; a file kennis cannot read is
reported with its path and what is wrong, and left as it is.

Earlier versions kept tags in `tags.yml`. kennis no longer reads it, and
an old one can be deleted.
