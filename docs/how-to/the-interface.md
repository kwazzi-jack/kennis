# The graphical interface

`kennis gui` opens the corpus in a browser tab: search, read, browse, write a
note, and run the whole of corpus management without a terminal.

```
kennis gui
```

## A browser tab

kennis serves a local web interface and opens it in your own browser.
There is no separate window: everything the interface does happens in
the tab.

The tab is served by the [kennis service](../explanation/service.md), which
`kennis gui` starts if it is not running; the command then returns.
**An open tab keeps kennis running**, however long it is left; once the last
kennis tab closes, the service stops by itself after `service.idle_minutes`
(30 by default). **Quit** at the end of the bar stops it now. If the service
stops while a tab is open - Quit in another tab, `kennis service stop`, a
newer kennis replacing it - the tab says so and names `kennis gui`, which
opens the window again at a new address. Quit refuses
while an add, an index or a sync is queued or running, because that work
would be lost.

On a remote machine - a cluster login node, say - forward the port and
open the address on your own computer:

```
kennis gui --no-browser
```

`--no-browser` prints the address and opens nothing. Without it, a
machine with no display may start a text browser such as `lynx` in the
terminal instead.

## On a machine not yet set up

With no configuration file, or no corpus where the settings say, `kennis gui`
serves a setup wizard instead of the window: the settings, the corpus, and
an agent to serve, as `kennis setup` asks them in the terminal. It stays in
the foreground meanwhile - Ctrl-C stops it - and its last step, **Open
kennis**, starts the service and takes the tab to the window.

## One window, many tabs

Every tab, and every `kennis gui`, opens the same service, so two tabs show
the same corpus and the same running tasks. After upgrading kennis,

```
kennis gui --replace
```

stops the running service and starts one from the new version. It refuses
while a task is queued or running.

## The address and the token

The command prints something like this and returns:

```text
Opened the kennis window
  + http://127.0.0.1:41287/?token=cQ6Nr53qZECwtkvA7QyWRjowELeIlbcZkETGEwOv7Nw
The token is in the address, and lasts as long as the service runs.
It runs while a window is open, stops by itself a while after the last one closes, and the next command starts it again.
```

Three things about that address are deliberate.

**It is loopback.** `127.0.0.1`, spelled out rather than `localhost`, and
never `0.0.0.0`. Your corpus is not on the network.

**The port is the kernel's choice.** A fixed port collides with whatever
else is on 8000, and - more to the point - makes the interface predictable
to find for anything else running on the same machine.

**The token is minted for this run.** Loopback is *not* private on a
shared machine: any other process, and any other account on the same host,
can reach 127.0.0.1. Cluster login nodes have other people on them. The
token arrives once in the address and is then held in a cookie, so it is
not on every request line and not sitting in the address bar to be copied
into a chat window by accident. It is also written, with the address, to
the service's record in kennis's state directory, readable by your account
alone, which is how every command finds the service. Other accounts
cannot read that file, and a program running as you could read the corpus
itself.

Every request is checked, including one for a stylesheet and one for a
route that does not exist.

## Searching and reading

The four scopes - `notes`, `literature`, `docs` and the projects'
`.context/` bundles - are the same four `kennis search` offers, and a hit's
words come from the same code, so the window and a terminal never disagree
about a title, a level or a handle. The window belongs to no project: it
searches every project kennis knows of, and a project filter narrows that to
one.

Each hit shows its measures above its title: an icon for the measure
(keywords, or meaning), a bar of five cells and the level in words. The
bar's colour is a third way of reading the level, after the number of cells
filled and the word, so nothing depends on telling the colours apart. The
key at the head of the results says what each measure is measured against;
open it for the details. Hits are listed in the order the search ranked
them, which combines both measures by rank, so a hit with weaker bars can
be listed first.

A result from `docs` names its project and version. When a project holds
more than one version, the search box has a **Versions** list for searching
others than the current one, and a document page lists the same page in
the other versions under **Also held** (see
[Add a documentation site](add-a-documentation-site.md#which-version-a-search-uses)).

The passage under a hit shows the part around the first match. **Show the
whole passage** opens it in place to the whole chunk, the text before and
after appearing around what was already shown, and the hit's title opens
the document at that passage.

The document keeps the search you opened it from: its search box holds the
words, the scope and the mode, and its way back to the results and its list
of matching passages search the same way again. Choosing a scope or a mode
while the search box is empty changes the address without adding a step to
the browser's history, so Back never stops at an empty search.

The **...** button in a hit's head, or a right-click on the hit, opens its
menu: open the document at the passage, tag it, or copy its words with
their citation in your citation style. A document's details copy its full
reference.

Opening a hit renders the document as HTML: headings, tables, code blocks,
and mathematics typeset with KaTeX.

A hit shows the tags on its passage and on its document, each in its
tag's colour. **Tag this passage** in the hit's menu tags it, and **Tag
this document** in a document's details tags it whole; the details also
list the document's tags, each with a button that removes it, and the
text shows each tagged passage's tags beside it. The pane lists every
tag, and a tag's page shows its passages first, each with its opening words
and its `kennis://` link, ready to cite. **Search within this tag** keeps a
search to it until **Show everything**. See
[Tag passages and documents](tag-passages.md).

**A figure is never fetched on your behalf.** A paper read from a web page
refers to images held elsewhere, and requesting one would tell that site
which document you are reading. So remote images are blocked, the host is
named, and **Load figures** loads them for that page.

To load one site's figures every time, name it once:

```console
$ kennis config set figures.trusted_hosts arxiv.org
```

A document's page then loads the figures held at that site over HTTPS, each
one as you scroll near it, so a paper with forty figures is not forty
requests on opening. Separate several sites with spaces. Only the site named
is trusted, not a site under it, and a search result's passage never loads a
remote figure. The setting is empty until you set it.

An image kept beside
its document is drawn, on the document's page and in a search result's
passage; a reference to a local figure that has no image shows as a
placeholder rather than a broken image. See
[Figures](add-documents.md#figures).

## Managing the corpus

The bar along the top holds the operations that change things. Each opens
a dialog, or a page if scripts are off:

| action | what it does |
|---|---|
| Add | a paper, a documentation site, a file or folder, or several groups at once |
| Note | write a note into the corpus, or into one project's `.context/` bundle |
| Index | build the search index for one collection or all three |
| Sync | converge the corpus with every installed pack; a project's context is synced from its menu in the pane, **Sync this project's context** |
| Pack | install a pack from the path to its `.ken.yml` |

A dialog closes with Escape, with its close button, or with the browser's
Back button, which leaves you on the page underneath rather than taking
you off it. After a dialog is closed, Back leaves the page as usual.

**Add has a tab for each kind of thing.** Paper has two ways in, as Zotero
has them: **Identifier** takes an arXiv ID, a DOI or an ADS bibcode and
looks it up as you type; **PDF** takes a PDF, chosen, by web address or by
path, with its identifier when the PDF does not show it or shows the wrong
one. Only the fields of the way chosen show, and only they are added from.
Documentation site takes the address of
the site or of the section you want, whose folder decides which pages are
taken, with the version the pages are filed under and whether to refresh
pages already held (see [Add a documentation site](add-a-documentation-site.md)); File takes a file or a folder and asks which collection;
Several by group takes a block per group, one item per line. Every field
says whether it is required, and an optional one says what an empty field
becomes. As you type, the dialog previews what the add would do: the
paper's title and the citekey it would get, a paper you already hold, or
the reason the add would refuse. It asks arXiv only once the identifier is
complete.

**Choose files** opens your own computer's file dialog, and **Choose a
folder** sends a whole folder with its sub-folders. The files go to kennis
through the same connection as the page, so this works the same when kennis
runs on another machine behind `ssh -L`. A document added this way records
that it was uploaded, under the name it was sent with. A folder may hold
any number of files; each is written to disk on the kennis computer as it
arrives. As for a folder path, its sub-folders become groups, and any
folder whose name begins with a dot, such as `.obsidian`, is skipped.
While the files are being sent, the foot of the dialog counts the
megabytes; the add begins once the last one has arrived. A path typed into
the field instead is read on the computer kennis runs on, without copying;
**Browse**, in a Several by group block, lists that computer's folders.

Each operation runs in the background and reports in the strip at the
bottom of every page, so a document conversion or a documentation crawl
shows what it is doing rather than appearing to hang: the item in hand,
and how many of how many are done.

**A second operation waits its turn.** It is queued behind the one running,
and the strip says what it is waiting for. An index build and a note do not
wait for each other.

**An operation that fails changes nothing.** What it did is placed in the
corpus only when it finishes, so the corpus is as it was and the operation
can be run again. If another write changed the same documents meanwhile,
the interface says so and that nothing was changed.

## When an add is refused

An add can be refused for reasons that have an obvious way out, and the
interface offers it as a button rather than as a command to retype.

A paper with no arXiv identifier, DOI or ADS bibcode on its first page
cannot go to literature - it has no bibliographic identity, so its citekey
would be invented and duplicate detection would have nothing to compare.
The refusal comes with **Add it to notes instead**, with the path already
filled in. Notes is a real answer here rather than a consolation prize:
notes have no natural key by design.

A first page offering two arXiv identifiers gets one radio button per
identifier. kennis does not choose, because choosing would be deciding
which paper it is.

A paper whose text no open copy exists for - behind a publisher, or an
arXiv paper with no rendering - needs a file only you can supply. When an
add or a sync ends with such papers, the window opens **Papers kennis could
not fetch**: each paper with a link to its page, where you may be able to
download it through your institution's access, and a button that opens your
browser's own file picker. **Add the files** adds every file you chose, in
one job; a paper you leave empty is skipped, and **Cancel** skips them all.
After a sync the paper is the pack's, filed as the sync would have filed it;
after an add it is yours. The dialog opens once, when the job ends in front
of you. Each paper stays in the job's outcome with **Choose the file**, so
closing the dialog is not the end of it.

## Noticing that something changed

A tab left open all afternoon is looking at a corpus a terminal may have
written to. Each page carries the revision it was drawn at and asks again
when the tab regains focus, so you are told to reload rather than shown
something stale.

It checks **on focus, never on a timer**. A timer would spend a subprocess
a minute forever, at an interval nobody can choose correctly.
