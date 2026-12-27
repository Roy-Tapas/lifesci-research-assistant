"""Find and start command-line tools such as gcloud, with no shell, on Windows and elsewhere.

On Windows the Google Cloud CLI is ``gcloud.cmd`` (next to an extensionless ``gcloud`` script that
Windows cannot run), and ``subprocess.run(["gcloud", ...])`` fails with ``FileNotFoundError``
[WinError 2] because CreateProcess only adds ``.exe``. So the program is looked up first with
``shutil.which`` (which honours PATHEXT) and started by its full path. A path with spaces is fine:
the arguments are a list, never one string.

A ``.cmd`` or ``.bat`` file is run by cmd.exe, which reads some characters in an argument as syntax
even inside quotes. For gcloud that is avoided altogether: ``gcloud.cmd`` only starts the SDK's own
Python on ``lib/gcloud.py``, so that is started directly (same interpreter, same ``-S`` flag, same
environment as the .cmd sets up) and any argument, quotes and filters included, arrives intact. For
any other .cmd or .bat the risky arguments are refused rather than quoted by guesswork.
"""

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

WINDOWS_PROGRAM_SUFFIXES = (".exe", ".cmd", ".bat", ".com")
BATCH_SUFFIXES = (".cmd", ".bat")
# Characters cmd.exe treats as syntax: % ^ & | < > ! " and line breaks.
CMD_SYNTAX = re.compile(r'[%^&|<>!"\r\n]')
INSTALL_HINT = {
    "gcloud": (
        "Install the Google Cloud CLI (https://cloud.google.com/sdk/docs/install), open a new "
        "terminal and check that `gcloud --version` works."
    ),
}


class ToolError(Exception):
    """A program could not be found or must not be started this way. The message is safe to print."""


def find_tool(
    name: str, *, path: str | None = None, windows: bool | None = None
) -> str:
    """The full path of the program ``name``, or ToolError that says how to get it.

    ``path`` replaces PATH and ``windows`` replaces the platform check (both are for tests)."""
    on_windows = (sys.platform == "win32") if windows is None else windows
    found = shutil.which(name, path=path)
    if found and on_windows and not found.lower().endswith(WINDOWS_PROGRAM_SUFFIXES):
        found = None  # an extensionless script (gcloud) that Windows cannot start
    if not found:
        hint = INSTALL_HINT.get(name, f"Install {name} and put it on PATH.")
        raise ToolError(f"{name} was not found on PATH. {hint}")
    return found


def check_arguments(program: str, args: Sequence[str]) -> None:
    """Refuse arguments that cmd.exe would read as syntax when ``program`` is a .cmd or .bat."""
    if not program.lower().endswith(BATCH_SUFFIXES):
        return
    for arg in args:
        if CMD_SYNTAX.search(arg):
            raise ToolError(
                f"{Path(program).name} runs through cmd.exe, which cannot take an argument "
                'containing any of  % ^ & | < > ! "  or a line break. Move the files to a '
                "folder whose path has none of them."
            )


def _sdk_root(program: str) -> Path | None:
    """The Cloud SDK folder when ``program`` is its gcloud.cmd (``<root>/bin/gcloud.cmd``)."""
    exe = Path(program)
    if exe.name.lower() != "gcloud.cmd":
        return None
    root = exe.resolve().parent.parent
    return root if (root / "lib" / "gcloud.py").is_file() else None


def gcloud_invocation(
    root: Path, base_env: Mapping[str, str]
) -> tuple[list[str], dict[str, str]]:
    """The interpreter command and environment that run ``lib/gcloud.py`` as gcloud.cmd would.

    Follows the cmd preamble: CLOUDSDK_PYTHON, else the bundled python.exe; ``-S`` unless
    CLOUDSDK_PYTHON_SITEPACKAGES is set; PYTHONHOME cleared; CLOUDSDK_ROOT_DIR set."""
    python = base_env.get("CLOUDSDK_PYTHON", "")
    bundled = root / "platform" / "bundledpython" / "python.exe"
    if not python and bundled.is_file():
        python = str(bundled)
    if not python:
        raise ToolError(
            "no Python for the Google Cloud CLI: set CLOUDSDK_PYTHON to a python.exe "
            "(the SDK normally brings its own under platform\\bundledpython)."
        )
    env = dict(base_env)
    env["CLOUDSDK_ROOT_DIR"] = str(root)
    env["CLOUDSDK_PYTHON"] = python
    env["PATH"] = str(root / "bin" / "sdk") + os.pathsep + env.get("PATH", "")
    env.pop("PYTHONHOME", None)
    if env.get("CLOUDSDK_ENCODING"):
        env["PYTHONIOENCODING"] = env["CLOUDSDK_ENCODING"]
    flags = env.get("CLOUDSDK_PYTHON_ARGS", "").split()
    flags = [f for f in flags if f != "-S"]
    if not env.get("CLOUDSDK_PYTHON_SITEPACKAGES"):
        flags.append("-S")
    env["CLOUDSDK_PYTHON_ARGS"] = " ".join(flags)
    return [python, *flags, str(root / "lib" / "gcloud.py")], env


def prepare_command(
    argv: Sequence[str],
    *,
    path: str | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[list[str], Mapping[str, str] | None]:
    """The command to start and the environment for it (None means inherit).

    gcloud.cmd becomes the SDK's Python on gcloud.py, so no cmd.exe reads the arguments."""
    if not argv:
        raise ToolError("no command to run")
    program = find_tool(argv[0], path=path)
    root = _sdk_root(program)
    if root is not None:
        head, new_env = gcloud_invocation(root, os.environ if env is None else env)
        return [*head, *argv[1:]], new_env
    check_arguments(program, argv[1:])
    return [program, *argv[1:]], env


def tool_command(argv: Sequence[str], *, path: str | None = None) -> list[str]:
    """``argv`` as the command that will really start: program path (or SDK Python) first."""
    return prepare_command(argv, path=path)[0]


def run_tool(
    argv: Sequence[str],
    *,
    path: str | None = None,
    env: Mapping[str, str] | None = None,
    **options: Any,
) -> "subprocess.CompletedProcess[Any]":
    """``subprocess.run`` for a program found by name. Never uses a shell."""
    if options.get("shell"):
        raise ToolError("a shell is never used to start a tool")
    check = options.pop("check", False)
    command, command_env = prepare_command(argv, path=path, env=env)
    return subprocess.run(command, check=check, env=command_env, **options)
