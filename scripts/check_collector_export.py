"""Prove that what the trace collector would export holds no question, answer, search text, e-mail
or account id. Free: no model call of its own.

The collector config in infra/terraform/otel/collector.yaml is run unchanged except that the
exporter is replaced by the ``debug`` exporter (which prints every span), so nothing leaves this
computer. One real local question goes through it; then this script reads the printed spans.

    uv run python scripts/check_collector_export.py config OUT.yaml       # write the debug config
    # start the agent with compose.collector-test.yaml, start the collector in its network
    # namespace (docker run ... --network container:<agent> ... --config=env:COLLECTOR_CONFIG),
    # ask one question, save `docker logs <collector>` to LOG, then:
    uv run python scripts/check_collector_export.py check LOG --needles NEEDLES.json

NEEDLES.json is a JSON list of strings that must not appear (the question, sentences of the answer,
the test account id). It is never committed. The check also fails on any e-mail address, and on any
attribute name that is not on the collector's allow-list (plus gcp.project_id).
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

CONFIG = (
    Path(__file__).resolve().parents[1]
    / "infra"
    / "terraform"
    / "otel"
    / "collector.yaml"
)
ATTRIBUTE = re.compile(r"^\s*-> (?P<key>\S+): (?P<type>\w+)\((?P<value>.*)\)\s*$")
# A real address ends in letters; "otlpreceiver@v0.166.0" (a source file in the collector's own log) does not.
EMAIL = re.compile(r"(?<![\w.])[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")
# Span links are not reached by the redaction processor. Claude Code puts one fixed pair on them
# (the link to the parent trace). Any other name or value on a link is still a problem.
TOLERATED = {("link.type", "parent_of")}
SPAN_NAME = re.compile(r"^\s*Name\s*: (?P<name>\S+)\s*$")


def debug_config(text: str) -> str:
    """The real collector config with the Google exporter and its login replaced by ``debug``."""
    cfg: dict[str, Any] = yaml.safe_load(text)
    cfg["exporters"] = {"debug": {"verbosity": "detailed"}}
    cfg["extensions"].pop("google_client_auth", None)
    service = cfg["service"]
    service["extensions"] = [
        e for e in service["extensions"] if e != "google_client_auth"
    ]
    service["pipelines"]["traces"]["exporters"] = ["debug"]
    return yaml.safe_dump(cfg, sort_keys=False)


def allowed_keys(text: str) -> set[str]:
    cfg = yaml.safe_load(text)
    keys: list[str] = cfg["processors"]["redaction"]["allowed_keys"]
    resource = cfg["processors"]["resource"]["attributes"]
    return set(keys) | {a["key"] for a in resource}


def attributes(log: str) -> list[tuple[str, str]]:
    """Every ``-> key: Type(value)`` pair the debug exporter printed (resource, span, event)."""
    found = []
    for line in log.splitlines():
        m = ATTRIBUTE.match(line.rstrip("\r"))
        if m:
            found.append((m["key"], m["value"]))
    return found


def span_names(log: str) -> list[str]:
    return [
        m["name"]
        for line in log.splitlines()
        if (m := SPAN_NAME.match(line.rstrip("\r")))
    ]


def problems(log: str, config_text: str, needles: list[str]) -> list[str]:
    """What is wrong with the exported spans; an empty list means nothing leaked."""
    out: list[str] = []
    allowed = allowed_keys(config_text)
    for key, value in attributes(log):
        if (key, value) in TOLERATED:
            continue
        if key not in allowed:
            out.append(f"attribute name not on the allow-list: {key}")
    for needle in needles:
        if needle and needle.lower() in log.lower():
            out.append(f"found text that must not be exported: {needle[:40]!r}")
    for mail in sorted(set(EMAIL.findall(log))):
        out.append(f"found an e-mail address: {mail}")
    if not span_names(log):
        out.append("no spans in the log: the check proves nothing")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("config")
    c.add_argument("out", type=Path)
    k = sub.add_parser("check")
    k.add_argument("log", type=Path)
    k.add_argument("--needles", type=Path, required=True)
    args = ap.parse_args()
    text = CONFIG.read_text(encoding="utf-8")
    if args.cmd == "config":
        args.out.write_text(debug_config(text), encoding="utf-8")
        print(f"wrote {args.out}")
        return 0
    log = args.log.read_text(encoding="utf-8", errors="replace")
    needles = json.loads(args.needles.read_text(encoding="utf-8"))
    bad = problems(log, text, needles)
    attrs = attributes(log)
    print(
        f"{len(span_names(log))} spans, {len(attrs)} attributes, {len({k for k, _ in attrs})} names"
    )
    print("attribute names seen:", ", ".join(sorted({k for k, _ in attrs})))
    for line in bad:
        print("PROBLEM:", line)
    print("PASS: nothing leaked" if not bad else "FAIL")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
