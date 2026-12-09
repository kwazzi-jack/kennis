# Configuration

kennis reads its settings from one TOML file, and its credentials from
somewhere else entirely. This page lists every key; the reasoning behind the
split is in [Keep credentials out of the config](../how-to/credentials.md).

## Where the file lives

```
kennis config path
```

The platform configuration directory, which on Linux is
`~/.config/kennis/config.toml`. Setting `KENNIS_CONFIG_DIR` overrides it,
which is what makes a throwaway configuration possible without touching your
own.

## Precedence

A value is taken from the first source that offers it:

1. **The environment**, as `KENNIS_<SECTION>_<FIELD>` - so
   `KENNIS_EMBEDDING_BACKEND` or `KENNIS_EMBEDDING_API_KEY_ENV`.
2. **`config.toml`** in the configuration directory.
3. **The default** shown in the tables below.

!!! note "Exact names, not nested delimiters"
    pydantic-settings can split an environment variable on `_` to find a
    nested field. kennis does not use that. `KENNIS_EMBEDDING_API_KEY_ENV`
    would resolve to `embedding.api.key.env`, match nothing, and be dropped
    **in silence** - the field keeps its default and the person who set the
    variable has no way to find out why. kennis walks its own model instead
    and looks each name up exactly.

A name in the file that kennis does not read - a misspelling such as
`chunking.sise`, or a setting a later kennis removed - has no effect.
Every command says so on stderr, and the settings page says so at the
head of its kennis section. The next change to the configuration removes
it, because every write renders the whole file from the settings kennis
has.

## Reading and changing settings

```
kennis config show                    # the whole file, as valid TOML
kennis config get                     # every setting and the value in effect
kennis config get embedding.model     # one value, unstyled, for scripts
kennis config get embedding           # one section's settings
kennis config info embedding.model    # what a setting is: its type, values, default
kennis config info embedding          # the same for each setting in a section
kennis config set embedding.backend ollama
kennis config reset embedding.backend # back to its default
kennis config init                    # the guided setup
```

**`config info` says what a setting is**, from the same descriptions and
types the settings page draws: its description, its type (text, a whole
number, true or false, or one of a list of values), the values it may
take, its default, its value now, and the settings it depends on. A
secret's value is never shown, only whether one is held. With no key it
describes every setting, `corpus.root` and `backup.folder` included.

**Empty is a value, and only reset gives the default.**
`kennis config set <key> ""`, or emptying a field on the settings page,
writes an empty value: `figures.trusted_hosts` takes it as "no hosts", and
a setting for which empty means nothing (a number, `embedding.model`,
`embedding.api_key_env`) refuses it. To put a setting back to its default,
use `kennis config reset <key>`, or the reset button beside the setting on
the settings page. An empty value is shown as `(unset)`.

**Settings are taken literally, and a default never follows another
setting.** The embedding model's default is `BAAI/bge-small-en-v1.5` whatever
the backend, and any backend may be set with any model. When a backend
cannot use the model it is given, the command that tried says so, names
`embedding.backend` and `embedding.model`, and says what kennis knows about
the name - for example that it is a model fastembed lists, set for ollama. A
failed conversion names the `conversion.quality` and `conversion.device` it
ran with, and a converted document records its quality in its frontmatter
as `source.quality`, in MinerU's own name for it: `flash` for `text-only`,
`basic` for `fast`, `standard` for `best` (Datalab's mode for Datalab).

**Every write leaves every setting in the file**, including those at their
default, whether it comes from `config set`, `config init` or the settings
page. The file then says what is in use, and it can be copied or synced to
another machine as it is. A value from the environment is never written into
it: an exported variable is for the shell that set it. `config init` replaces
the whole file, so on an existing one it asks first, and anything edited by
hand, comments included, is lost.

**The settings page offers every setting** except two: `corpus.root`, because
changing it under an open window moves the corpus from under every page, and
`backup.folder`, which is chosen on the page's Backup tab. `config init`
asks only the settings where the right answer depends on you.

The page has five tabs, each with its own address: Window (this window's
appearance, kept by the browser and not in the configuration file),
Searching, Documents, System and Backup. A tab saves its own settings and
leaves the others as they are; its Save button stays at the foot of the
window however long the tab is, and what the save came to is said beside
it. `retrieval.default_collections` is drawn as chips: drag one, or use its
two arrows, to change the order, and untick one to leave it out of a
default search.

The `[logging]` section is read when kennis starts, so a change to it takes
effect the next time a command runs or the window is opened.

`kennis config show` writes the file to standard output and its warnings to
standard error, so `kennis config show > config.toml` produces a usable file
rather than one with a warning in the middle.

`kennis config get <key>` prints the bare value with no styling, so it can be
read by a script. `kennis config get` with no key prints the whole set,
highlighted.

## Completing commands and setting names in the shell

kennis completes its commands, options and the names of settings when the
shell is told to ask it. Add one line to the shell's startup file:

```
eval "$(_KENNIS_COMPLETE=bash_source kennis)"   # ~/.bashrc
eval "$(_KENNIS_COMPLETE=zsh_source kennis)"    # ~/.zshrc
_KENNIS_COMPLETE=fish_source kennis | source    # ~/.config/fish/completions/kennis.fish
```

Then `kennis config set conversion.t` followed by Tab offers
`conversion.threads` and `conversion.timeout_minutes`.

## Every setting

--8<-- "reference/_settings-table.md"

## Settings kennis deliberately does not offer

A setting that nothing honours is worse than a missing one, because it is a
promise. Where the design defers a mechanism, its setting is absent rather
than present and ignored.

## The model

::: kennis.engine.settings.Settings
    options:
      heading_level: 3
      show_root_heading: false
