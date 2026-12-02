"""Settings such as webhook URLs and the SMTP password, read from a ``.env`` file.

Exporting ``IPMG_SMTP_PASSWORD`` in every shell, or writing it into a service
unit, is what this exists to stop. IPMG reads, least specific first:

1. ``~/.config/ipmg/.env`` (under ``$XDG_CONFIG_HOME`` when it is set);
2. the file ``$IPMG_ENV_FILE`` names, for services;
3. the file ``--env-file PATH`` names.

A later file wins over an earlier one, a variable already in the environment
wins over every file, and a flag wins over both, as with ``ipmg.toml``.

A ``.env`` in the current folder is never read on its own: a cloned
repository could ship one that sends your scan results to its author's
webhook. Only ``IPMG_*`` variables are taken, so a file can't set ``PATH``
or ``LD_PRELOAD`` for the process.
"""

from __future__ import annotations

import argparse
import os
import stat
from collections.abc import MutableMapping
from pathlib import Path

from ipmg.exceptions import ConfigError
from ipmg.reporting import ui

FLAG = "--env-file"
#: Names a file to read, for services that can set one variable but not many.
ENV_FILE_VAR = "IPMG_ENV_FILE"
#: Only variables with this prefix are read from a file.
PREFIX = "IPMG_"
#: The user's file, under XDG_CONFIG_HOME or ~/.config.
USER_ENV = Path("ipmg") / ".env"


def user_env_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / USER_ENV


def add_env_file_argument(parser: argparse.ArgumentParser) -> None:
    """List ``--env-file`` in ``--help`` and completion. :func:`take_flag` handles it
    before any parser runs, so a parser never sees its value."""
    parser.add_argument(
        FLAG,
        metavar="PATH",
        default=None,
        help=(
            "Read IPMG_* settings, such as webhook URLs and the SMTP password, from this "
            f".env file as well as ~/.config/{USER_ENV.as_posix()} and ${ENV_FILE_VAR}. "
            "Variables already set in the environment win."
        ),
    )


def take_flag(argv: list[str]) -> tuple[list[str], str | None]:
    """Split ``--env-file PATH`` (or ``--env-file=PATH``) out of ``argv``.

    It is taken out before any command parses its arguments, so it works the
    same for a scan, ``ipmg web``, and ``ipmg diff``.
    """
    rest: list[str] = []
    path: str | None = None
    arguments = iter(argv)
    for argument in arguments:
        if argument == FLAG:
            path = next(arguments, None)
            if not path or path.startswith("-"):
                raise ConfigError(f"{FLAG} needs a path to a .env file.")
        elif argument.startswith(FLAG + "="):
            path = argument.split("=", 1)[1]
            if not path:
                raise ConfigError(f"{FLAG} needs a path to a .env file.")
        else:
            rest.append(argument)
    return rest, path


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    # Unquoted, a " #" starts a comment.
    return value.split(" #", 1)[0].rstrip()


def parse(text: str, path: Path) -> dict[str, str]:
    """The ``IPMG_*`` variables in a ``.env`` file's text.

    ``KEY=VALUE`` per line, with optional ``export``, quotes, blank lines, and
    ``#`` comments. A malformed line is an error naming its line number, but
    never its contents, which may be a password.
    """
    found: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, equals, value = line.partition("=")
        key = key.strip()
        if not equals or not key or not key.replace("_", "").isalnum():
            raise ConfigError(f"{path}, line {number}: expected NAME=value.")
        if key.startswith(PREFIX):
            found[key] = _unquote(value)
    return found


def _warn_if_shared(path: Path) -> None:
    """A file that holds a password should be readable by its owner only."""
    if os.name == "nt":  # pragma: no cover - POSIX permissions only
        return
    try:
        mode = path.stat().st_mode
    except OSError:
        return
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        ui.warn(
            f"{path} can be read by other users, and may hold passwords. "
            f"Restrict it with: chmod 600 {path}"
        )


def _read(path: Path) -> dict[str, str]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Settings file '{path}' could not be read: {exc}") from exc
    _warn_if_shared(path)
    return parse(text, path)


def _named(value: str, origin: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_file():
        raise ConfigError(f"Settings file '{value}' ({origin}) was not found.")
    return path


def load(explicit: str | None, environ: MutableMapping[str, str] | None = None) -> list[Path]:
    """Add the ``.env`` files' ``IPMG_*`` variables to ``environ``; returns the files read.

    A variable ``environ`` already has is left alone. A file named by
    ``--env-file`` or ``IPMG_ENV_FILE`` must exist; the user's file is optional.
    """
    environ = os.environ if environ is None else environ
    paths = []
    if user_env_path().is_file():
        paths.append(user_env_path())
    if environ.get(ENV_FILE_VAR, "").strip():
        paths.append(_named(environ[ENV_FILE_VAR].strip(), ENV_FILE_VAR))
    if explicit is not None:
        paths.append(_named(explicit, FLAG))

    merged: dict[str, str] = {}
    for path in paths:
        merged.update(_read(path))
    for key, value in merged.items():
        environ.setdefault(key, value)
    return paths
