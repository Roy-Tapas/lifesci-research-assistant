"""A collector that stops working must never fail or slow an answer. No paid call.

Runs the real Claude Code process (through the Agent SDK, as the agent service does) against a
fake local Anthropic API, once for each state of the OTLP endpoint the sidecar would be in:

  sink        a collector that answers every export at once (the healthy case, the baseline)
  closed      nothing listens on the port (the collector crashed)
  blackhole   the port accepts connections and never answers (the collector hangs)

Each run must finish with the answer, and the closed and blackhole runs must not take longer than
the baseline by more than --slack seconds. Run it inside the agent image (Linux, like Cloud Run):

  docker run --rm -v "$PWD/scripts/check_collector_failure.py:/check.py:ro" \
      --entrypoint python lifesci_research-agent /check.py
"""

import argparse
import asyncio
import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ANSWER = "fake answer 42"


def sse(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()


class FakeAnthropic(BaseHTTPRequestHandler):
    """Answers any POST to /v1/messages with a one-sentence streamed reply."""

    def log_message(self, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if not self.path.startswith("/v1/messages"):
            self.send_response(404)
            self.end_headers()
            return
        msg = {
            "id": "msg_fake", "type": "message", "role": "assistant", "model": body.get("model", "m"),
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 5, "output_tokens": 1},
        }  # fmt: skip
        events = [
            ("message_start", {"type": "message_start", "message": msg}),
            ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": ANSWER}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 4}}),
            ("message_stop", {"type": "message_stop"}),
        ]  # fmt: skip
        if body.get("stream"):
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            for name, data in events:
                self.wfile.write(sse(name, data))
            return
        out = dict(
            msg, content=[{"type": "text", "text": ANSWER}], stop_reason="end_turn"
        )
        out["usage"] = {"input_tokens": 5, "output_tokens": 4}
        raw = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Sink(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("content-length") or 0))
        self.send_response(200)
        self.send_header("content-type", "application/x-protobuf")
        self.send_header("content-length", "0")
        self.end_headers()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def serve(handler: type[BaseHTTPRequestHandler], port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def blackhole(port: int) -> socket.socket:
    """Accepts connections and never reads or answers."""
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(64)
    held: list[socket.socket] = []

    def accept() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            held.append(conn)

    threading.Thread(target=accept, daemon=True).start()
    return srv


async def one_answer(api_port: int, otlp_port: int) -> tuple[str, float, float]:
    """(answer, seconds until the answer arrived, seconds until the process had exited)."""
    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query

    options = ClaudeAgentOptions(
        model="claude-sonnet-5-5",
        max_turns=1,
        allowed_tools=[],
        env={
            "ANTHROPIC_API_KEY": "fake-key-not-real",
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{api_port}",
            "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
            "CLAUDE_CODE_ENHANCED_TELEMETRY_BETA": "1",
            "OTEL_TRACES_EXPORTER": "otlp",
            "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
            "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://127.0.0.1:{otlp_port}",
            "OTEL_TRACES_EXPORT_INTERVAL": "1000",
            "OTEL_SERVICE_NAME": "lifesci-agent",
        },
    )
    started = time.monotonic()
    text = ""
    answered = 0.0
    async for message in query(prompt="say the fake answer", options=options):
        if isinstance(message, ResultMessage):
            text = str(message.result or "")
            answered = time.monotonic() - started
            if message.is_error:
                text = "ERROR: " + text
    return text, answered, time.monotonic() - started


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--slack", type=float, default=3.0, help="seconds a broken collector may add"
    )
    ap.add_argument("--repeat", type=int, default=2)
    args = ap.parse_args()
    api_port = free_port()
    serve(FakeAnthropic, api_port)
    results: dict[str, list[float]] = {}
    failures: list[str] = []
    for state in ("sink", "closed", "blackhole"):
        port = free_port()
        closer: Any = None
        if state == "sink":
            closer = serve(Sink, port)
        elif state == "blackhole":
            closer = blackhole(port)
        for _ in range(args.repeat):
            text, took, exited = asyncio.run(one_answer(api_port, port))
            results.setdefault(state, []).append(took)
            print(
                f"{state:10s} answer after {took:5.2f}s, process gone after {exited:5.2f}s  {text!r}"
            )
            if ANSWER not in text:
                failures.append(f"{state}: the answer did not arrive ({text[:60]!r})")
        if isinstance(closer, ThreadingHTTPServer):
            closer.shutdown()
        elif closer is not None:
            closer.close()
    base = min(results["sink"])
    for state in ("closed", "blackhole"):
        worst = max(results[state])
        if worst > base + args.slack:
            failures.append(
                f"{state}: {worst:.2f}s is more than {args.slack}s over the baseline {base:.2f}s"
            )
    for line in failures:
        print("PROBLEM:", line)
    print(
        "PASS: a broken collector changes neither the answer nor the time"
        if not failures
        else "FAIL"
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
