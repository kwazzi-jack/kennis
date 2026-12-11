# Install

kennis is published on PyPI as `kennis`. This page installs it, checks that
it runs, and says where it keeps things; the
[tutorial](tutorial.md) then builds a first corpus.

## Requirements

| what | why |
|---|---|
| Python 3.12 to 3.14 | kennis uses PEP 695 type aliases; MinerU does not yet support 3.15 |
| [uv](https://docs.astral.sh/uv/) | recommended; `pipx` and `pip` also install the published package |
| `git` | the corpus is a repository; checked once at `corpus init`, with no fallback |

kennis is developed and used on Linux, and macOS runs its tests. **Windows is
not yet working properly**: the tests run there, but expect far more bugs
than on Linux.

## Install kennis

```
uv tool install kennis                # the command line, the window and PDF conversion
uv tool install "kennis[mcp]"         # and the MCP server for agents
```

`uv tool install` gives kennis an environment of its own and puts the
`kennis` command on your PATH. `pipx install kennis` does the same, and
`pip install kennis` installs it into whatever environment is active.

Install the `mcp` extra if you mean to connect an AI agent; without it,
`kennis serve` refuses and names the command above.

### PDF conversion

kennis converts PDFs, DOCX, PPTX and XLSX locally with MinerU, which is part
of the install. It runs its models on ONNX Runtime and llama.cpp, so on
Linux and Windows it needs no PyTorch; on a Mac with Apple Silicon MinerU
brings PyTorch itself. MinerU has no build for an Intel Mac, so kennis
cannot convert PDFs there.

The first conversion downloads MinerU's models, about 2 GB, from Hugging
Face, and later conversions use the copy kept in `~/.mineru`. A graphics
card is used where MinerU finds one (Vulkan on Linux and Windows, Metal on
a Mac); nothing else is needed for it. Three settings, `conversion.quality`,
`conversion.device` and `conversion.threads`, choose how carefully it reads,
whether it uses the graphics card, and how many processor threads it may
take: see the [configuration reference](../reference/configuration.md).

MinerU's models are public, but the Hugging Face library sends any token
it finds, from `HF_TOKEN` or the file `hf auth login` writes, and refuses
the download when that token is no longer valid. kennis then downloads
again without the token. If that is refused too, the conversion stops
with a message naming Hugging Face; the cause is then the network, a
proxy, or `HF_ENDPOINT`, not the document.

## Check it

```
kennis --version
kennis config path
```

The second prints where your configuration file is, which does not exist
until `kennis config init` writes it in the tutorial's first step.

## Where kennis puts things

| what | where | override |
|---|---|---|
| configuration | `~/.config/kennis/config.toml` | `KENNIS_CONFIG_DIR` |
| credentials | `~/.config/kennis/credentials.toml` | `KENNIS_CONFIG_DIR` |
| the corpus | `~/.local/share/kennis` | `corpus.root` |
| recent searches, the service's record | `~/.local/state/kennis` | `KENNIS_STATE_DIR` |
| the log | `~/.local/state/kennis/log/kennis.log` | `KENNIS_LOG_DIR`, else `log/` inside `KENNIS_STATE_DIR` |
| embedding models | `~/.cache/kennis/models` | - |

These are the XDG defaults; on macOS and Windows they are the platform
equivalents, and `kennis config path` prints the real one. Every setting can
also be given as an environment variable, such as `KENNIS_EMBEDDING_BACKEND`.

Setting `KENNIS_CONFIG_DIR` and `KENNIS_CORPUS_ROOT` is the clean way to try
kennis without touching a configuration or corpus you already have.

Before you add anything, read [where your data goes](../privacy.md): what
kennis stores, where, and which actions send anything off the machine.

## Upgrade

Install again, with the extras you use:

```
uv tool install --force "kennis[mcp]"    # or "kennis" without the MCP server
```

`uv tool upgrade kennis` upgrades only within the requirement kennis was
first installed with: a version pin, a git address and tag, or a folder
stays as it was given, and only kennis's dependencies move. Installing
again replaces that requirement with the newest release on PyPI. To see
what kennis was installed from, run `uv tool list --show-version-specifiers`.
A development build is such a pinned installation: it is installed from
its tag, as
`uv tool install --force "kennis[mcp] @ git+https://github.com/kwazzi-jack/kennis@<tag>"`,
and the next release replaces it the same way.

A kennis service started by the earlier installation is replaced by the next
command that finds it idle, because its code differs from the new client's.
While it runs a task, commands wait for that task to end; `kennis service
watch` follows the task, and Ctrl-C there cancels it. An agent's MCP server
is a process of the earlier installation too, so restart the agent's
session.

## Next

[Tutorial: your first corpus](tutorial.md).

## From source

For working on kennis itself, or running an unreleased version.
[CONTRIBUTING.md](https://github.com/kwazzi-jack/kennis/blob/main/CONTRIBUTING.md)
says how changes are made.

```
git clone https://github.com/kwazzi-jack/kennis.git
cd kennis
uv sync --extra mcp
uv run kennis --help
```

!!! warning "A bare `uv sync` removes extras"
    `uv sync` syncs the default set, which **uninstalls** the `mcp` extra if
    you had it. Once you are using it, always say `uv sync --extra mcp`.

### A source checkout as a tool on your PATH

To get a `kennis` command from a checkout instead of prefixing everything
with `uv run`:

```
uv tool install .                     # kennis, the window and PDF conversion
uv tool install "kennis[mcp] @ ."     # and the MCP server for agents
```

`uv tool install` links only the requested package's executables, so `mineru`
itself does not land on your PATH. kennis finds it in the environment it was
installed into.

!!! note "`uv tool install` ignores the lockfile"
    It resolves fresh from `pyproject.toml`, so a dependency can land on a
    newer major version than the one `uv.lock` pins and the suite was run
    against. To install the locked versions, export them as constraints
    first:

    ```
    uv export --frozen --no-hashes --extra mcp --no-emit-project --no-dev > constraints.txt
    uv tool install --reinstall --constraints constraints.txt "kennis[mcp] @ ."
    ```

To upgrade after pulling, run the same two commands again.
