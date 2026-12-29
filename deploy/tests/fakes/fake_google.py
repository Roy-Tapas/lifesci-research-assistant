"""A fake of the three Google REST APIs the deployment scripts call (Secret Manager, Cloud SQL
Admin, and service health URLs), served on 127.0.0.1. It remembers every secret value it is given,
so a test can search for those values everywhere they must never appear.
"""

import base64
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PROJECT = "your-gcp-project-id"
SECRETS = [
    "database-url", "anthropic-api-key", "mcp-token", "visitor-assertion-key", "ui-secret",
    "turnstile-secret", "api-database-url", "mcp-database-url", "ingest-database-url",
]  # fmt: skip


class FakeGoogle:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.requests: list[dict] = []
        self.reset()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def reset(self) -> None:
        self.secrets: dict[str, dict] = {
            n: {"annotations": {}, "versions": []} for n in SECRETS
        }
        self.db_password_history: list[str] = []
        self.ops: dict[str, int] = {}
        self.op_polls = 0
        self.public_services: set[str] = set()  # services the health URL answers without a login
        self.op_error = False
        self.ready_failures: dict[str, int] = {}  # service -> /ready answers 503 this many times first
        self.ready_calls: dict[str, int] = {}
        self.faults: list[dict] = []
        self.requests.clear()
        self.killed_hold = threading.Event()

    def close(self) -> None:
        self.killed_hold.set()
        self.httpd.shutdown()
        self.httpd.server_close()

    # ---- what a test reads
    def enabled_values(self, name: str) -> list[str]:
        return [
            v["value"]
            for v in self.secrets[name]["versions"]
            if v["state"] == "ENABLED"
        ]

    def all_secret_values(self) -> set[str]:
        vals = {v["value"] for s in self.secrets.values() for v in s["versions"]}
        return vals | set(self.db_password_history)

    def latest_url_password(self) -> str | None:
        vals = self.enabled_values("database-url")
        if not vals:
            return None
        m = re.match(r"postgresql://[^:]+:([^@]+)@", vals[-1])
        return m.group(1) if m else None

    def marker_set(self) -> bool:
        return "lifesci-db-sync-pending" in self.secrets["database-url"]["annotations"]

    def add_versions(self, name: str, states: list[str]) -> None:
        for i, s in enumerate(states):
            self.secrets[name]["versions"].append(
                {
                    "state": s,
                    "value": f"preloaded-{name}-{i}-{len(self.secrets[name]['versions'])}",
                }
            )

    def migrate_ran(self) -> None:
        for n in ("api-database-url", "mcp-database-url", "ingest-database-url"):
            self.add_versions(n, ["ENABLED"])

    def calls(self, method: str, contains: str) -> list[dict]:
        return [
            r for r in self.requests if r["method"] == method and contains in r["path"]
        ]

    # ---- the server
    def _take_fault(self, key: str) -> dict | None:
        with self.lock:
            for f in self.faults:
                if f["match"] in key and f["times"] > 0:
                    if f.get("skip", 0) > 0:
                        f["skip"] -= 1
                        continue
                    f["times"] -= 1
                    return f
        return None

    def _handler(self):
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a) -> None:  # silence
                pass

            def _send(
                self, code: int, body: object | None = None, raw: bytes | None = None
            ) -> None:
                data = (
                    raw
                    if raw is not None
                    else (b"" if body is None else json.dumps(body).encode())
                )
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _handle(self) -> None:
                u = urlparse(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
                path = re.sub(r"^/[a-z.]+\.googleapis\.com", "", u.path)
                q = parse_qs(u.query)
                key = f"{self.command} {path}"
                outer.requests.append(
                    {
                        "method": self.command,
                        "path": path,
                        "query": u.query,
                        "body": body,
                        "auth": self.headers.get("Authorization"),
                    }
                )
                if path.startswith("/__admin/"):
                    if path.endswith("migrate-ran"):
                        outer.migrate_ran()
                    elif path.endswith("preload"):
                        outer.add_versions(body["name"], body["states"])
                    elif path.endswith("fault"):
                        outer.faults.append(
                            {
                                "match": body["match"],
                                "mode": body["mode"],
                                "times": body.get("times", 1),
                                "after_apply": body.get("after_apply", False),
                                "skip": body.get("skip", 0),
                            }
                        )
                    elif path.endswith("reset"):
                        outer.reset()
                    return self._send(200, {})
                if path.startswith("/svc/"):  # service health URLs for 06
                    authed = self.headers.get("Authorization", "").startswith("Bearer ")
                    service = path.split("/")[2]
                    left = outer.ready_failures.get(service, 0)
                    if path.endswith("/ready") and left > 0:  # a cold instance still starting
                        outer.ready_failures[service] = left - 1
                        outer.ready_calls[service] = outer.ready_calls.get(service, 0) + 1
                        return self._send(503, {})
                    if path.endswith("/ready"):
                        outer.ready_calls[service] = outer.ready_calls.get(service, 0) + 1
                    return self._send(
                        200 if authed or service in outer.public_services else 403, {}
                    )
                fault = outer._take_fault(key)
                if fault and not fault["after_apply"] and self._fault(fault):
                    return None
                result = self._route(self.command, path, q, body)
                if fault and fault["after_apply"] and self._fault(fault):
                    return None
                return self._send(result[0], result[1])

            def _fault(self, f: dict) -> bool:
                mode = f["mode"]
                if mode.startswith("status:"):
                    self._send(
                        int(mode.split(":")[1]), {"error": {"message": "injected"}}
                    )
                elif mode == "reset":
                    self.connection.close()
                elif mode == "hang":
                    outer.killed_hold.wait(120)
                    self.connection.close()
                elif mode == "empty200":
                    self._send(200, raw=b"")
                return True

            def _route(
                self, method: str, path: str, q: dict, body: dict
            ) -> tuple[int, object]:
                m = re.match(
                    rf"^/v1/projects/{PROJECT}/secrets/([a-z-]+)(:addVersion|/versions)?$",
                    path,
                )
                if m:
                    name, tail = m.group(1), m.group(2)
                    sec = outer.secrets.get(name)
                    if sec is None:
                        return 404, {"error": {"message": "not found"}}
                    if tail == ":addVersion":
                        value = base64.b64decode(body["payload"]["data"]).decode()
                        sec["versions"].append({"state": "ENABLED", "value": value})
                        n = len(sec["versions"])
                        return 200, {
                            "name": f"projects/1/secrets/{name}/versions/{n}",
                            "state": "ENABLED",
                        }
                    if tail == "/versions":
                        vs = [
                            {
                                "name": f"projects/1/secrets/{name}/versions/{i + 1}",
                                "state": v["state"],
                            }
                            for i, v in reversed(list(enumerate(sec["versions"])))
                        ]
                        if "filter" in q and "ENABLED" in q["filter"][0]:
                            vs = [v for v in vs if v["state"] == "ENABLED"]
                        if not vs:
                            return 200, {}
                        size = int(q.get("pageSize", ["25"])[0])
                        start = int(q.get("pageToken", ["0"])[0])
                        page = vs[start : start + size]
                        reply: dict = {"versions": page, "totalSize": len(vs)}
                        if start + size < len(vs):
                            reply["nextPageToken"] = str(start + size)
                        return 200, reply
                    if method == "PATCH":
                        sec["annotations"] = body.get("annotations", {})
                    reply = {"name": f"projects/1/secrets/{name}"}
                    if sec["annotations"]:
                        reply["annotations"] = sec["annotations"]
                    return 200, reply
                m = re.match(rf"^/v1/projects/{PROJECT}/instances/[\w-]+/users$", path)
                if m and method == "PUT":
                    outer.db_password_history.append(body["password"])
                    op = f"op-{len(outer.db_password_history)}"
                    outer.ops[op] = 0
                    return 200, {"name": op, "status": "PENDING"}
                m = re.match(rf"^/v1/projects/{PROJECT}/operations/([\w-]+)$", path)
                if m:
                    outer.ops[m.group(1)] += 1
                    if outer.ops[m.group(1)] <= outer.op_polls:
                        return 200, {"name": m.group(1), "status": "RUNNING"}
                    if outer.op_error:
                        return 200, {
                            "name": m.group(1),
                            "status": "DONE",
                            "error": {"errors": [{"code": "BOOM"}]},
                        }
                    return 200, {"name": m.group(1), "status": "DONE"}
                return 404, {"error": {"message": f"fake: no route {method} {path}"}}

            do_GET = do_PUT = do_POST = do_PATCH = _handle

        return H


def wait_until(pred, seconds: float = 30) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False
