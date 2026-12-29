"""Shared machinery for testing the PowerShell deployment scripts under Windows PowerShell 5.1.

Each script is run from start to finish in a real powershell.exe, inside a throw-away copy of the
repository, with fake gcloud/terraform/docker/gitleaks/uv programs first on PATH and a fake Google
REST server. Nothing here touches Google Cloud, Terraform state or a real Docker daemon.
"""

import base64
import json
import os
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FAKES = Path(__file__).resolve().parent / "fakes"
PS51 = (
    Path(os.environ.get("SystemRoot", r"C:\Windows"))
    / "System32/WindowsPowerShell/v1.0/powershell.exe"
)
ANTHROPIC = "sk-ant-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
TURNSTILE = "0x4AAAAAAA-turnstile-secret-9876543210"
FOUNDATION = [
    "google_sql_database_instance.main", "google_sql_database.app", "google_sql_user.app",
    "google_storage_bucket.corpus", "google_artifact_registry_repository.images",
    "google_compute_network.main", "google_compute_subnetwork.run",
    "google_service_networking_connection.private_services",
    "google_model_armor_template.screening", "google_project_iam_custom_role.embedding_caller",
]  # fmt: skip
DIGEST_OF = "sha256:" + "ab" * 32


@dataclass
class Result:
    rc: int
    out: str
    err: str

    @property
    def text(self) -> str:
        return self.out + "\n" + self.err


class Sandbox:
    def __init__(self, base: Path, google) -> None:
        self.google = google
        self.extra_env: dict[str, str] = {}  # per test: extra variables for the script
        self.root = base / "repo"
        self.fake = base / "fake"
        self.fake.mkdir(parents=True)
        shutil.copytree(
            ROOT / "scripts/deploy",
            self.root / "scripts/deploy",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        tf = self.root / "infra/terraform"
        tf.mkdir(parents=True)
        for f in (ROOT / "infra/terraform").glob("*.tf"):
            shutil.copy(f, tf / f.name)
        (tf / ".terraform").mkdir()
        (tf / "terraform.tfvars").write_text('project_id = "your-gcp-project-id"\n')
        (self.root / "data/raw").mkdir(parents=True)
        (self.root / "data/raw/checksums.json").write_text("{}")
        shutil.copy(ROOT / ".gitignore", self.root / ".gitignore")
        shutil.copy(ROOT / ".gitleaks.toml", self.root / ".gitleaks.toml")
        (self.root / "README.md").write_text("x")
        for cmd in (
            ["init", "-q"],
            ["config", "user.email", "t@example.test"],
            ["config", "user.name", "t"],
            ["add", "-A"],
            ["commit", "-q", "-m", "x"],
        ):
            subprocess.run(
                ["git", "-C", str(self.root), *cmd], check=True, capture_output=True
            )
        self.bin = base / "bin"
        self.bin.mkdir()
        for tool in ("gcloud", "terraform", "docker", "gitleaks", "uv"):
            (self.bin / f"{tool}.cmd").write_text(
                f'@"{sys.executable}" "{FAKES / "fake_cli.py"}" {tool} %*\r\n@exit /b %ERRORLEVEL%\r\n'
            )
        self.token = "ya29.fake-" + uuid.uuid4().hex
        self.home = base / "home"
        self.home.mkdir()
        self.tf = tf
        self.set_scenario({})
        self.set_state({"tf_state": list(FOUNDATION), "enabled_apis": None})

    # ---- scenario and state
    def set_scenario(self, extra: dict) -> None:
        urls = {n: f"{self.google.base}/svc/{n}" for n in ("ui", "api", "agent", "mcp")}
        outs = {
            "db_private_ip": "10.1.2.3", "db_instance": "lifesci-pg", "db_user": "lifesci_app", "db_name": "lifesci",
            "artifact_registry": "us-central1-docker.pkg.dev/your-gcp-project-id/lifesci", "corpus_bucket": "your-gcp-project-id-corpus",
            "service_urls": urls,
        }  # fmt: skip
        sc = {"tf_outputs": outs} | extra
        (self.fake / "scenario.json").write_text(json.dumps(sc))

    def add_scenario(self, **kw) -> None:
        cur = json.loads((self.fake / "scenario.json").read_text())
        cur.update(kw)
        (self.fake / "scenario.json").write_text(json.dumps(cur))

    def set_state(self, st: dict) -> None:
        (self.fake / "state.json").write_text(json.dumps(st))

    def state(self) -> dict:
        return json.loads((self.fake / "state.json").read_text())

    def pin_images(self) -> None:
        imgs = {
            n: f"us-central1-docker.pkg.dev/your-gcp-project-id/lifesci/{n}@{DIGEST_OF}"
            for n in ("api", "ui", "agent", "mcp", "ingestion")
        }
        (self.tf / "images.auto.tfvars.json").write_text(json.dumps({"images": imgs}))

    def calls(self) -> list[dict]:
        p = self.fake / "calls.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def called(self, tool: str, *words: str) -> bool:
        return any(
            c["tool"] == tool and all(w in c["argv"] for w in words)
            for c in self.calls()
        )

    # ---- running
    def env(self, script: str, args: dict | None, answers: list[str] | None) -> dict:
        sysroot = os.environ.get("SystemRoot", r"C:\Windows")
        git_dir = str(Path(shutil.which("git") or "").parent)
        path = os.pathsep.join(
            [
                str(self.bin),
                git_dir,
                f"{sysroot}\\System32",
                sysroot,
                f"{sysroot}\\System32\\WindowsPowerShell\\v1.0",
            ]
        )
        base = {
            k: v
            for k, v in os.environ.items()
            if not k.upper().startswith(
                ("GOOGLE", "CLOUDSDK", "ANTHROPIC", "GCP_", "LIFESCI_", "LSCI_")
            )
        }
        return base | {
            "PATH": path, "USERPROFILE": str(self.home), "CLOUDSDK_CONFIG": str(self.home / "gcloud"),
            "FAKE_DIR": str(self.fake), "FAKE_API": self.google.base, "FAKE_TOKEN": self.token,
            "LIFESCI_GOOGLE_API_BASE": self.google.base, "LIFESCI_API_RETRY_DELAY": "0",
            "LSCI_SCRIPT": str(self.root / "scripts/deploy" / script), "LSCI_ARGS": json.dumps(args or {}),
            "LSCI_ANSWERS": json.dumps(answers or []),
        } | self.extra_env  # fmt: skip

    def start(
        self, script: str, args: dict | None = None, answers: list[str] | None = None
    ) -> subprocess.Popen:
        cmd = [
            str(PS51),
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(FAKES / "run-script.ps1"),
        ]
        return subprocess.Popen(
            cmd,
            cwd=self.root,
            env=self.env(script, args, answers),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def run(
        self,
        script: str,
        args: dict | None = None,
        answers: list[str] | None = None,
        timeout: int = 240,
    ) -> Result:
        proc = self.start(script, args, answers)
        out, err = proc.communicate(timeout=timeout)
        return Result(proc.returncode, out, err)

    def snippet(self, code: str, answers: list[str] | None = None) -> Result:
        """Run a few lines of PowerShell after common.ps1 has been loaded (for testing helpers)."""
        (self.root / "scripts/deploy/_snippet.ps1").write_text(
            '. "$PSScriptRoot\\common.ps1"\n' + code + "\n"
        )
        return self.run("_snippet.ps1", answers=answers)

    def run_raw(self, file: Path, *extra: str, timeout: int = 240) -> Result:
        env = self.env("x", None, None)
        r = subprocess.run(
            [
                str(PS51),
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(file),
                *extra,
            ],
            check=False,
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return Result(r.returncode, r.stdout, r.stderr)

    # ---- the no-leak proof
    def leaks(self, results: list[Result], typed: list[str]) -> list[str]:
        """Every place a secret value (or the access token) shows up where it must not."""
        values = (
            {v for v in self.google.all_secret_values() if len(v) >= 8}
            | {v for v in typed if len(v) >= 8}
            | {self.token}
        )
        needles = {v for v in values} | {
            base64.b64encode(v.encode()).decode() for v in values
        }
        found = []
        for r in results:
            for n in needles:
                if n in r.text:
                    found.append(f"output contains a secret ({n[:6]}...)")
        for p in self.root.rglob("*"):
            if p.is_file() and ".git" not in p.parts:
                data = p.read_bytes()
                for n in needles:
                    if n.encode() in data:
                        found.append(f"file {p.name} contains a secret")
        for p in self.fake.rglob(
            "*"
        ):  # includes calls.jsonl: every command line any fake tool saw
            if p.is_file():
                data = p.read_bytes()
                for n in needles:
                    if n.encode() in data:
                        found.append(f"fake-tool log {p.name} contains a secret")
        return found

    def kill(self, proc: subprocess.Popen) -> None:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
        proc.communicate()
