import json
from pathlib import Path

import httpx
import pytest
from ingestion.fetch import sha256

from ingestion import stage


class _Tokens:
    def token(self) -> str:
        return "fake-token"


def _corpus(directory: Path, files: dict[str, bytes]) -> dict[str, str]:
    directory.mkdir(parents=True, exist_ok=True)
    checksums = {}
    for name, data in files.items():
        (directory / name).write_bytes(data)
        checksums[name] = sha256(data)
    (directory / "checksums.json").write_text(json.dumps(checksums))
    return checksums


def _bucket(
    objects: dict[str, bytes], seen: list[httpx.Request] | None = None
) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        assert request.headers["authorization"] == "Bearer fake-token"
        path = request.url.path
        if path == "/storage/v1/b/bkt/o":
            prefix = request.url.params["prefix"]
            names = [n for n in objects if n.startswith(prefix)]
            return httpx.Response(200, json={"items": [{"name": n} for n in names]})
        name = path.split("/o/", 1)[1].replace("%2F", "/")
        return httpx.Response(200, content=objects[name])

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_parse_uri() -> None:
    assert stage.parse_uri("gs://my-bucket/corpus-v1/") == ("my-bucket", "corpus-v1")
    for bad in (
        "my-bucket/x",
        "gs://UPPER/x",
        "gs://b/../x",
        "http://b/x",
        "gs://b/a b",
    ):
        with pytest.raises(stage.StageError):
            stage.parse_uri(bad)


def test_verify_reports_missing_changed_and_extra_files(tmp_path: Path) -> None:
    sums = _corpus(
        tmp_path, {"PMC1.xml": b"<article/>", "PMC2.xml": b"<article>2</article>"}
    )
    assert stage.verify(tmp_path, sums, 2) == []
    (tmp_path / "PMC1.xml").write_bytes(b"changed")
    (tmp_path / "PMC2.xml").unlink()
    (tmp_path / "PMC3.xml").write_bytes(b"extra")
    assert stage.verify(tmp_path, sums, 3) == [
        "PMC1.xml: checksum differs",
        "PMC2.xml: missing",
        "expected 3 files in checksums.json, found 2",
        "PMC3.xml: not in checksums.json",
    ]


def test_verify_refuses_odd_names(tmp_path: Path) -> None:
    sums = {"../evil.xml": "0" * 64}
    assert stage.verify(tmp_path, sums, None) == ["../evil.xml: unexpected name"]


def test_pull_downloads_and_verifies(tmp_path: Path) -> None:
    source = tmp_path / "src"
    sums = _corpus(
        source,
        {"PMC1.xml": b"<article>1</article>", "PMC2.xml": b"<article>2</article>"},
    )
    objects = {f"corpus-v1/{p.name}": p.read_bytes() for p in source.iterdir()}
    objects["corpus-v1/notes.txt"] = b"ignored"
    seen: list[httpx.Request] = []
    count = stage.pull(
        "bkt",
        "corpus-v1",
        tmp_path / "out",
        expect=2,
        tokens=_Tokens(),
        http=_bucket(objects, seen),
    )
    assert count == len(sums) == 2
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == [
        "PMC1.xml", "PMC2.xml", "checksums.json",
    ]  # fmt: skip
    assert all(r.url.scheme == "https" for r in seen)


def test_pull_stops_on_a_tampered_file(tmp_path: Path) -> None:
    source = tmp_path / "src"
    _corpus(source, {"PMC1.xml": b"<article>1</article>"})
    objects = {f"corpus-v1/{p.name}": p.read_bytes() for p in source.iterdir()}
    objects["corpus-v1/PMC1.xml"] = b"<article>tampered</article>"
    with pytest.raises(stage.StageError, match="PMC1.xml: checksum differs"):
        stage.pull(
            "bkt",
            "corpus-v1",
            tmp_path / "out",
            expect=1,
            tokens=_Tokens(),
            http=_bucket(objects),
        )


def test_pull_stops_on_the_wrong_count_and_on_no_checksums(tmp_path: Path) -> None:
    source = tmp_path / "src"
    _corpus(source, {"PMC1.xml": b"<article>1</article>"})
    objects = {f"corpus-v1/{p.name}": p.read_bytes() for p in source.iterdir()}
    with pytest.raises(stage.StageError, match="expected 50"):
        stage.pull(
            "bkt",
            "corpus-v1",
            tmp_path / "a",
            expect=50,
            tokens=_Tokens(),
            http=_bucket(objects),
        )
    del objects["corpus-v1/checksums.json"]
    with pytest.raises(stage.StageError, match="checksums.json is missing"):
        stage.pull(
            "bkt",
            "corpus-v1",
            tmp_path / "b",
            expect=None,
            tokens=_Tokens(),
            http=_bucket(objects),
        )


def test_push_checks_first_then_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _corpus(tmp_path, {"PMC1.xml": b"<article>1</article>"})
    ran: list[list[str]] = []
    monkeypatch.setattr(stage, "run_tool", lambda cmd, check: ran.append(cmd))
    assert stage.push("bkt", "corpus-v1", tmp_path, expect=1) == 1
    assert (
        ran[0][:3] == ["gcloud", "storage", "cp"]
        and ran[0][-1] == "gs://bkt/corpus-v1/"
    )
    (tmp_path / "PMC1.xml").write_bytes(b"changed")
    with pytest.raises(stage.StageError):
        stage.push("bkt", "corpus-v1", tmp_path, expect=1)
    assert len(ran) == 1  # nothing was copied the second time


def test_main_reports_failure_without_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert stage.main(["pull", "not-a-uri", str(tmp_path)]) == 1
    assert "stage pull failed" in capsys.readouterr().out


def test_main_says_how_to_install_gcloud_when_it_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _corpus(tmp_path, {"PMC1.xml": b"<article>1</article>"})
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    code = stage.main(["push", "gs://bkt/corpus-v1", "--source", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 1
    assert "gcloud was not found" in out and "gcloud --version" in out
    assert "Traceback" not in out


def test_push_command_with_awkward_paths_reaches_gcloud_py(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    from cloudauth.tools import run_tool

    root = tmp_path / "Program Files (x86)" / "Cloud SDK"
    (root / "bin").mkdir(parents=True)
    (root / "lib").mkdir()
    cmd = root / "bin" / "gcloud.cmd"
    cmd.write_text("@echo off\r\nexit /b 99\r\n")
    cmd.chmod(0o755)
    seen = tmp_path / "argv.json"
    (root / "lib" / "gcloud.py").write_text(
        "import json, os, sys\n"
        "open(os.environ['FAKE_ARGV'], 'w').write(json.dumps(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    source = tmp_path / "my papers (new) & more"
    _corpus(source, {"PMC1.xml": b"<a/>"})
    monkeypatch.setenv("FAKE_ARGV", str(seen))
    monkeypatch.setenv("CLOUDSDK_PYTHON", sys.executable)
    command = stage.push_command("bkt", "raw", source)
    command[0] = str(cmd)
    run_tool(command, check=True)
    assert json.loads(seen.read_text()) == command[1:]
