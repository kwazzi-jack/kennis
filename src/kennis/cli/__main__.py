"""The `kennis` command.

The group every subcommand attaches to, and the two options that belong to
every command because they are about output rather than about work:
`--quiet` and `--no-progress`. Both are applied to `display` once, here, so
no engine function ever receives a verbosity flag.

**A domain error becomes a message, never a traceback.** Every `KennisError`
carries the command that resolves it, and this is where that is turned into
the two lines a user sees. A traceback would be the engine's internals
printed at someone who asked a question.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import click

from kennis import __version__
from kennis.cli import display
from kennis.cli.commands import (
    backup_group,
    cite_command,
    config_group,
    context_group,
    corpus_group,
    gui_command,
    link_group,
    open_command,
    pack_group,
    read_command,
    remember_command,
    search_command,
    serve_command,
    service_group,
    setup_command,
    tag_command,
    tags_command,
    untag_command,
)
from kennis.cli.group import KennisGroup
from kennis.logs import start_logging_as_configured

if TYPE_CHECKING:
    from kennis.engine.settings import Settings


def _settings_at_start() -> Settings | None:
    """The configuration as every command starts, or None if it will not load.

    A configuration that will not load still gets a log, at the defaults,
    and every message: the log is how the reason gets read, and the command
    reports the failure itself when it loads the settings again.
    """
    from kennis.engine.errors import SettingsError
    from kennis.engine.settings import load_settings

    try:
        return load_settings()
    except SettingsError:
        return None


def _say_unknown_settings() -> None:
    """Name the file's settings that kennis does not read (#480).

    On stderr always, so no report's bytes change: `search` stands for
    what an agent sees, `config show` is a TOML payload, and under `serve`
    stdout is the wire.
    """
    from kennis.engine.settings import config_path, unknown_settings
    from kennis.render.settings import describe_unknown_settings

    keys = unknown_settings()
    if not keys:
        return
    sentence = describe_unknown_settings(keys, str(config_path()))
    logging.getLogger("kennis.cli").warning("%s", sentence)
    display.note(sentence, stderr=True)


def _print_version(context: click.Context, given: bool) -> None:
    """The version, and for a build not from PyPI where it came from: a
    dev tag carries its release's version, and said nothing else (Brian,
    2026-12-11). Read only when asked, so no other command pays for it."""
    if not given or context.resilient_parsing:
        return
    from kennis import installation

    found = installation.source()
    click.echo(f"kennis, version {__version__}" + (f" ({found})" if found else ""))
    context.exit()


@click.group(cls=KennisGroup, context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "-V",
    "--version",
    is_flag=True,
    expose_value=False,
    is_eager=True,
    callback=lambda context, parameter, given: _print_version(context, given),
    help="Show the version, and where kennis was installed from, and exit.",
)
@click.option("-q", "--quiet", is_flag=True, help="Print nothing but failures.")
@click.option(
    "--no-progress", is_flag=True, help="Suppress live progress bars, not the report."
)
@click.pass_context
def main(ctx: click.Context, *, quiet: bool, no_progress: bool) -> None:
    """A knowledge and memory system for people and AI agents."""
    display.set_verbosity(quiet=quiet, progress=not no_progress)
    settings = _settings_at_start()
    display.set_messages("all" if settings is None else settings.terminal.messages)
    # Always on, because the log is what you ask for when something went
    # wrong and it has to already exist by then.
    start_logging_as_configured(None if settings is None else settings.logging)
    logging.getLogger("kennis.cli").info("kennis %s", __version__)
    _say_unknown_settings()
    # Which command, with which parameters, is logged by `KennisCommand` -
    # after this callback, so the handler above already exists. Click 8.5
    # exposes no useful remainder at the group level, and each command
    # knowing its own parameters is the better record anyway.
    del ctx


main.add_command(setup_command)
main.add_command(corpus_group)
main.add_command(config_group)
main.add_command(backup_group)
main.add_command(context_group)
main.add_command(pack_group)
main.add_command(search_command)
main.add_command(read_command)
main.add_command(cite_command)
main.add_command(tag_command)
main.add_command(untag_command)
main.add_command(tags_command)
main.add_command(remember_command)
main.add_command(gui_command)
main.add_command(open_command)
main.add_command(link_group)
main.add_command(serve_command)
main.add_command(service_group)


if __name__ == "__main__":
    main()
