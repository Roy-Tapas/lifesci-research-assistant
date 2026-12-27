"""A fake of the two Google services the code talks to without a key file, for the local
cloud-mode check (deploy/cloud-check). Standard library only.

 - The metadata server: GET .../service-accounts/default/identity?audience=URL gives a token-shaped
   string and remembers the audience; .../token gives a fake access token.
 - Model Armor: POST /v1/projects/P/locations/L/templates/T:sanitizeUserPrompt and
   :sanitizeModelResponse. The text "[[flag]]" is a MATCH_FOUND, "[[partial]]" a PARTIAL run,
   "[[error]]" an HTTP 503, anything else NO_MATCH_FOUND with SUCCESS.
 - GET /_seen lists the audiences asked for, so the check can prove the services authenticate.

It checks nothing about who is calling. It exists only on a laptop, on a private Docker network.
"""

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

SEEN: list[str] = []
FAKE_JWT = "ZmFrZQ.ZmFrZQ.ZmFrZQ"


def verdict(text: str) -> tuple[int, dict[str, object]]:
    if "[[error]]" in text:
        return 503, {"error": {"code": 503}}
    state, invocation = "NO_MATCH_FOUND", "SUCCESS"
    if "[[flag]]" in text:
        state = "MATCH_FOUND"
    elif "[[partial]]" in text:
        invocation = "PARTIAL"
    return 200, {
        "sanitizationResult": {
            "filterMatchState": state,
            "invocationResult": invocation,
            "filterResults": {
                "pi_and_jailbreak": {
                    "piAndJailbreakFilterResult": {
                        "executionState": "EXECUTION_SUCCESS",
                        "matchState": state,
                    }
                }
            },
        }
    }


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: object, ctype: str = "application/json") -> None:
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        if url.path.endswith("/service-accounts/default/identity"):
            if self.headers.get("Metadata-Flavor") != "Google":
                return self._send(403, "missing Metadata-Flavor")
            SEEN.append(parse_qs(url.query).get("audience", [""])[0])
            return self._send(200, FAKE_JWT, "text/plain")
        if url.path.endswith("/service-accounts/default/token"):
            return self._send(
                200, {"access_token": "fake-access-token", "expires_in": 3599}
            )
        if url.path == "/_seen":
            return self._send(200, sorted(set(SEEN)))
        self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.headers.get("Authorization") != "Bearer fake-access-token":
            return self._send(401, {"error": "no token"})
        if re.search(r":sanitize(UserPrompt|ModelResponse)$", self.path):
            data = body.get("userPromptData") or body.get("modelResponseData") or {}
            status, answer = verdict(str(data.get("text", "")))
            return self._send(status, answer)
        self._send(404, {"error": "not found"})

    def log_message(
        self, *args: object
    ) -> None:  # never log request lines (they hold paths)
        return


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
