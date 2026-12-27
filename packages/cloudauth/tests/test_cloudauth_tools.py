import json
import subprocess
import sys
from pathlib import Path

import pytest
from cloudauth import tools
from cloudauth.tools import (
    ToolError,
    check_arguments,
    find_tool,
    run_tool,
    tool_command,
)

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="needs cmd.exe")


def _fake_gcloud(folder: Path) -> Path:
    """What the Cloud SDK really has: an extensionless script and gcloud.cmd that prints its args."""
    folder.mkdir(parents=True)
    (folder / "gcloud").write_text("#!/bin/sh\nexit 9\n")
    cmd = folder / "gcloud.cmd"
    cmd.write_text("@echo off\r\necho ARGS:%1;%2\r\nexit /b 7\r\n")
    return cmd


@windows_only
def test_plain_subprocess_cannot_start_a_cmd_shim(tmp_path: Path) -> None:
    """The bug: the bare name fails with WinError 2 although the folder is on PATH."""
    folder = tmp_path / "Cloud SDK" / "bin"
    _fake_gcloud(folder)
    with pytest.raises(FileNotFoundError):
        subprocess.run(["gcloud", "x"], env={"PATH": str(folder)}, check=False)


@windows_only
def test_runs_a_real_cmd_in_a_folder_with_spaces(tmp_path: Path) -> None:
    folder = tmp_path / "example-user" / "Google Cloud SDK" / "bin"
    cmd = _fake_gcloud(folder)
    assert find_tool("gcloud", path=str(folder)).lower() == str(cmd).lower()
    source = tmp_path / "my papers"
    source.mkdir()
    done = run_tool(
        ["gcloud", "storage", str(source / "PMC1.xml")],
        path=str(folder),
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 7  # the exit code of the .cmd comes through
    assert "ARGS:storage;" in done.stdout
    assert f"{source / 'PMC1.xml'}" in done.stdout.replace('"', "")


@windows_only
def test_check_true_raises_with_the_cmd_exit_code(tmp_path: Path) -> None:
    folder = tmp_path / "a b"
    _fake_gcloud(folder)
    with pytest.raises(subprocess.CalledProcessError) as err:
        run_tool(["gcloud", "x"], path=str(folder), check=True, capture_output=True)
    assert err.value.returncode == 7


def test_missing_tool_message_names_the_fix(tmp_path: Path) -> None:
    with pytest.raises(ToolError, match=r"gcloud was not found.*gcloud --version"):
        find_tool("gcloud", path=str(tmp_path))
    with pytest.raises(ToolError, match="Install nosuchtool"):
        find_tool("nosuchtool", path=str(tmp_path))


def test_extensionless_script_is_not_a_windows_program(tmp_path: Path) -> None:
    (tmp_path / "gcloud").write_text("#!/bin/sh\n")
    (tmp_path / "gcloud").chmod(0o755)
    with pytest.raises(ToolError):
        find_tool("gcloud", path=str(tmp_path), windows=True)


def test_cmd_syntax_characters_are_refused_for_batch_files_only() -> None:
    for bad in ("a&b", "100%", "x|y", 'q"q', "a^b", "a\nb", "<x>"):
        with pytest.raises(ToolError, match="cmd.exe"):
            check_arguments(r"C:\Program Files\gcloud.cmd", ["ok", bad])
    check_arguments(r"C:\bin\docker.exe", ["a&b"])  # a real program takes it literally
    check_arguments(
        r"C:\Program Files\gcloud.cmd", ["gs://b/p/", r"C:\my files\a (1).xml"]
    )


def test_tool_command_replaces_only_the_program(tmp_path: Path) -> None:
    program = Path(sys.executable)
    got = tool_command([program.name, "-c", "pass"], path=str(program.parent))
    assert got[1:] == ["-c", "pass"] and Path(got[0]).name.lower().startswith("python")
    with pytest.raises(ToolError):
        tool_command([])


def test_shell_is_never_allowed() -> None:
    with pytest.raises(ToolError, match="shell"):
        run_tool([sys.executable, "-c", "pass"], shell=True)


def test_run_tool_runs_a_real_program() -> None:
    done = run_tool(
        [sys.executable, "-c", "print('hi')"], capture_output=True, text=True
    )
    assert done.stdout.strip() == "hi"
    assert tools.WINDOWS_PROGRAM_SUFFIXES


# --- gcloud.cmd is never run through cmd.exe: the SDK's Python starts gcloud.py directly ---------

FAKE_GCLOUD_PY = """\
import json, os, sys
with open(os.environ["FAKE_GCLOUD_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "root": os.environ.get("CLOUDSDK_ROOT_DIR"),
                        "flags": sys.flags.no_site, "home": os.environ.get("PYTHONHOME")}) + "\\n")
if "executions" in sys.argv:
    print("lifesci-admin-abc12")
elif "logging" in sys.argv:
    print("a log line")
sys.exit(int(os.environ.get("FAKE_GCLOUD_EXIT", "0")))
"""

NASTY = [
    'resource.type="cloud_run_job" AND labels."run.googleapis.com/execution_name"="x"',
    "100% ^ & | < > ! (done)",
    "line one\nline two",
    r"C:\my files\a (1) & b.xml",
    "--format=value(textPayload)",
    "",
    "trailing backslash\\",
    'ends with quote"',
]


def _fake_sdk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A Cloud SDK in a folder with spaces: bin/gcloud.cmd and lib/gcloud.py that records argv."""
    root = tmp_path / "example-user" / "Google Cloud SDK" / "google-cloud-sdk"
    (root / "bin").mkdir(parents=True)
    (root / "lib").mkdir()
    cmd = root / "bin" / "gcloud.cmd"
    cmd.write_text("@echo off\r\necho RAN THE CMD\r\nexit /b 99\r\n")
    cmd.chmod(0o755)
    (root / "lib" / "gcloud.py").write_text(FAKE_GCLOUD_PY, encoding="utf-8")
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("CLOUDSDK_PYTHON", sys.executable)
    monkeypatch.setenv("FAKE_GCLOUD_LOG", str(log))
    monkeypatch.delenv("CLOUDSDK_PYTHON_SITEPACKAGES", raising=False)
    monkeypatch.setenv("PYTHONHOME", "")
    return cmd, log


def _calls(log: Path) -> list[dict[str, object]]:
    return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]


def test_gcloud_cmd_becomes_python_on_gcloud_py(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cmd, _ = _fake_sdk(tmp_path, monkeypatch)
    command, env = tools.prepare_command([str(cmd), "run", "jobs"])
    assert command[:2] == [sys.executable, "-S"]
    assert command[2].startswith(str(cmd.parents[1])) and command[2].endswith(
        "gcloud.py"
    )
    assert command[3:] == ["run", "jobs"]
    assert env is not None and env["CLOUDSDK_ROOT_DIR"] == str(cmd.parents[1])
    assert "PYTHONHOME" not in env


@pytest.mark.parametrize("nasty", NASTY)
def test_any_argument_reaches_gcloud_py_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nasty: str
) -> None:
    cmd, log = _fake_sdk(tmp_path, monkeypatch)
    done = run_tool(
        [str(cmd), "logging", "read", nasty, "--x"], capture_output=True, text=True
    )
    assert done.returncode == 0 and "RAN THE CMD" not in done.stdout
    (call,) = _calls(log)
    assert call["argv"] == ["logging", "read", nasty, "--x"]
    assert call["flags"] == 1  # -S, as gcloud.cmd passes it


def test_site_packages_flag_follows_the_sdk_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cmd, _ = _fake_sdk(tmp_path, monkeypatch)
    monkeypatch.setenv("CLOUDSDK_PYTHON_SITEPACKAGES", "1")
    command, _env = tools.prepare_command([str(cmd), "x"])
    assert "-S" not in command


def test_exit_code_and_check_come_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cmd, _ = _fake_sdk(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_GCLOUD_EXIT", "3")
    assert run_tool([str(cmd), "x"], capture_output=True).returncode == 3
    with pytest.raises(subprocess.CalledProcessError):
        run_tool([str(cmd), "x"], check=True, capture_output=True)


def test_explicit_env_is_used_and_not_modified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cmd, _ = _fake_sdk(tmp_path, monkeypatch)
    given = {"PATH": "p", "CLOUDSDK_PYTHON": sys.executable}
    _command, env = tools.prepare_command([str(cmd), "x"], env=given)
    assert given == {"PATH": "p", "CLOUDSDK_PYTHON": sys.executable}
    assert env is not None and env["PATH"].endswith("p")


def test_no_python_for_gcloud_is_a_clear_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cmd, _ = _fake_sdk(tmp_path, monkeypatch)
    monkeypatch.delenv("CLOUDSDK_PYTHON")
    with pytest.raises(ToolError, match="CLOUDSDK_PYTHON"):
        tools.prepare_command([str(cmd), "x"])


def test_other_batch_files_keep_the_guard(tmp_path: Path) -> None:
    other = tmp_path / "bin" / "tool.cmd"
    other.parent.mkdir()
    other.write_text("@echo off\r\n")
    other.chmod(0o755)
    with pytest.raises(ToolError, match="cmd.exe"):
        tools.prepare_command([str(other), 'a"b'])
    assert tools.prepare_command([str(other), "ab"])[0] == [str(other), "ab"]


def test_a_cmd_named_gcloud_without_the_sdk_layout_is_not_rewritten(
    tmp_path: Path,
) -> None:
    lone = tmp_path / "bin" / "gcloud.cmd"
    lone.parent.mkdir()
    lone.write_text("@echo off\r\n")
    lone.chmod(0o755)
    assert tools._sdk_root(str(lone)) is None
    assert tools._sdk_root(str(tmp_path / "bin" / "docker.exe")) is None
