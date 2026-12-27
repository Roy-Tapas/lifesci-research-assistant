"""Replay Cloud Run's startup probe against one agent image, locally and for free.

The container gets Cloud Run's limits (1 CPU, 2 GiB, PORT=8080), dummy secrets (never real ones)
and an MCP address that answers 403, which is what Cloud Run IAM answers before the invoker
binding exists. The probe is the one in infra/terraform/services.tf: GET /healthz every 5 s,
3 s timeout, 12 failures allowed. Usage:

    python deploy/cloud-check/startup_probe.py <image> [--expect pass|fail]

Prints the time to the first 200 (the measured startup time) or the failing status and body.
Exit code 0 when the outcome matches --expect (default: pass).
"""

import argparse
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

PERIOD, TIMEOUT, FAILURES = 5, 3, 12  # keep equal to startup_probe in services.tf
NETWORK = f"probe-{uuid.uuid4().hex[:8]}"
STUB = (
    "import http.server as h\n"
    "class H(h.BaseHTTPRequestHandler):\n"
    "    def do_POST(s): s.send_response(403); s.end_headers(); s.wfile.write(b'denied')\n"
    "    do_GET = do_POST\n"
    "h.HTTPServer(('0.0.0.0', 8001), H).serve_forever()\n"
)


def docker(*args: str, check: bool = True) -> str:
    done = subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=check
    )
    return done.stdout.strip()


def probe(url: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
    except OSError as e:
        return 0, type(e).__name__


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--expect", choices=["pass", "fail"], default="pass")
    args = ap.parse_args()
    docker("network", "create", NETWORK)
    stub = docker(
        "run",
        "-d",
        "--rm",
        "--network",
        NETWORK,
        "--network-alias",
        "mcp-stub",
        "python:3.12-slim",
        "python",
        "-c",
        STUB,
    )
    agent = ""
    try:
        started = time.monotonic()
        agent = docker(
            "run",
            "-d",
            "--network",
            NETWORK,
            "--cpus",
            "1",
            "--memory",
            "2g",
            "-p",
            "127.0.0.1::8080",
            "-e",
            "PORT=8080",
            "-e",
            "MCP_URL=http://mcp-stub:8001/mcp",
            "-e",
            "CLAUDE_MODEL=m",
            "-e",
            "ANTHROPIC_API_KEY=dummy-not-a-secret",
            "-e",
            "MCP_TOKEN=dummy-not-a-secret",
            args.image,
        )
        host_port = docker("port", agent, "8080/tcp").splitlines()[0].rsplit(":", 1)[1]
        url = f"http://127.0.0.1:{host_port}/healthz"
        status, body, passed, elapsed = 0, "", False, 0.0
        for _ in range(FAILURES):
            status, body = probe(url)
            elapsed = time.monotonic() - started
            if status == 200:
                passed = True
                break
            time.sleep(PERIOD)
        window = FAILURES * PERIOD
        if passed:
            print(f"PASS: first 200 after {elapsed:.1f}s (probe allows {window}s)")
        else:
            print(
                f"FAIL: still {status} {body} after {FAILURES} probes ({elapsed:.0f}s)"
            )
        return 0 if passed == (args.expect == "pass") else 1
    finally:
        if agent:
            docker("rm", "-f", agent, check=False)
        docker("rm", "-f", stub, check=False)
        docker("network", "rm", NETWORK, check=False)


if __name__ == "__main__":
    sys.exit(main())
