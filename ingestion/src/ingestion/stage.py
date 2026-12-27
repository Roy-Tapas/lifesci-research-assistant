"""Copy the corpus between the laptop and a private Cloud Storage bucket, with checksums.

The cloud ingestion job does not download papers again: it pulls the exact files you ingested
locally, so both databases hold the same passages (ADR 0020).

  push (laptop, after `gcloud auth application-default login`)::

      uv run python -m ingestion.stage push gs://BUCKET/corpus-v1

  pull (the ingestion job, with its own service account)::

      python -m ingestion.stage pull gs://BUCKET/corpus-v1 data/raw --expect 50

Both directions check every file's SHA-256 against ``checksums.json`` (the one Git tracks, which
the manifest of ``push`` was made from) and stop at the first difference. The papers themselves are
never in Git or in an image. Only the Cloud Storage JSON API is used, over HTTPS, with a token from
the metadata server or the laptop's gcloud login. Nothing here prints a token.
"""

import argparse
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

import httpx
from cloudauth import AccessTokenSource
from cloudauth.tools import ToolError, run_tool

from ingestion.fetch import CHECKSUMS_NAME, load_checksums, sha256

API = "https://storage.googleapis.com"
BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$")
PREFIX_RE = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")
FILE_RE = re.compile(r"^(PMC[0-9]{1,12}\.xml|checksums\.json)$")
TIMEOUT_SECONDS = 60.0


class TokenSource(Protocol):
    def token(self) -> str: ...


class StageError(Exception):
    """The staged corpus is not what was expected. The message names files, never content."""


def parse_uri(uri: str) -> tuple[str, str]:
    """``gs://bucket/prefix`` -> (bucket, prefix without slashes at the ends)."""
    if not uri.startswith("gs://"):
        raise StageError("the location must look like gs://BUCKET/PREFIX")
    bucket, _, prefix = uri[5:].partition("/")
    prefix = prefix.strip("/")
    if not BUCKET_RE.match(bucket) or not PREFIX_RE.match(prefix):
        raise StageError("invalid bucket or prefix")
    return bucket, prefix


def verify(directory: Path, checksums: dict[str, str], expect: int | None) -> list[str]:
    """Files in ``directory`` that are missing or whose SHA-256 differs from ``checksums``."""
    problems = []
    for name, digest in sorted(checksums.items()):
        path = directory / name
        if not FILE_RE.match(name):
            problems.append(f"{name}: unexpected name")
        elif not path.is_file():
            problems.append(f"{name}: missing")
        elif sha256(path.read_bytes()) != digest:
            problems.append(f"{name}: checksum differs")
    if expect is not None and len(checksums) != expect:
        problems.append(
            f"expected {expect} files in checksums.json, found {len(checksums)}"
        )
    extra = sorted(p.name for p in directory.glob("*.xml") if p.name not in checksums)
    problems += [f"{name}: not in checksums.json" for name in extra]
    return problems


def _headers(tokens: TokenSource) -> dict[str, str]:
    return {"Authorization": f"Bearer {tokens.token()}"}


def pull(
    bucket: str,
    prefix: str,
    out: Path,
    *,
    expect: int | None,
    tokens: TokenSource,
    http: httpx.Client,
) -> int:
    """Download every object under the prefix into ``out`` and verify it. Returns the count."""
    out.mkdir(parents=True, exist_ok=True)
    names: list[str] = []
    page = ""
    while True:
        params = {"prefix": prefix + "/", "fields": "items(name),nextPageToken"}
        if page:
            params["pageToken"] = page
        listing = http.get(
            f"{API}/storage/v1/b/{bucket}/o", params=params, headers=_headers(tokens)
        )
        listing.raise_for_status()
        body = listing.json()
        names += [item["name"] for item in body.get("items", [])]
        page = body.get("nextPageToken", "")
        if not page:
            break
    wanted = [n for n in names if FILE_RE.match(n.rsplit("/", 1)[-1])]
    for name in wanted:
        response = http.get(
            f"{API}/storage/v1/b/{bucket}/o/{quote(name, safe='')}",
            params={"alt": "media"},
            headers=_headers(tokens),
        )
        response.raise_for_status()
        (out / name.rsplit("/", 1)[-1]).write_bytes(response.content)
    checksums = load_checksums(out / CHECKSUMS_NAME)
    if not checksums:
        raise StageError("checksums.json is missing or empty in the bucket")
    problems = verify(out, checksums, expect)
    if problems:
        raise StageError("; ".join(problems[:10]))
    return len(checksums)


def push_command(bucket: str, prefix: str, source: Path) -> list[str]:
    """The gcloud command that copies the verified files. No secret is involved.

    ``gcloud`` is a name here; ``run_tool`` finds its full path (gcloud.cmd on Windows)."""
    files = sorted(str(p) for p in source.glob("PMC*.xml")) + [
        str(source / CHECKSUMS_NAME)
    ]
    return ["gcloud", "storage", "cp", *files, f"gs://{bucket}/{prefix}/"]


def push(bucket: str, prefix: str, source: Path, *, expect: int | None) -> int:
    checksums = load_checksums(source / CHECKSUMS_NAME)
    if not checksums:
        raise StageError(f"{source / CHECKSUMS_NAME} is missing or empty")
    problems = verify(source, checksums, expect)
    if problems:
        raise StageError("; ".join(problems[:10]))
    run_tool(push_command(bucket, prefix, source), check=True)
    return len(checksums)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("push", "pull"):
        p = sub.add_parser(name)
        p.add_argument("uri")
        p.add_argument(
            "--expect", type=int, default=None, help="the file count to require"
        )
    sub.choices["push"].add_argument("--source", type=Path, default=Path("data/raw"))
    sub.choices["pull"].add_argument("out", type=Path)
    args = parser.parse_args(argv)
    try:
        bucket, prefix = parse_uri(args.uri)
        if args.action == "push":
            count = push(bucket, prefix, args.source, expect=args.expect)
        else:
            with httpx.Client(timeout=TIMEOUT_SECONDS) as http:
                count = pull(
                    bucket,
                    prefix,
                    args.out,
                    expect=args.expect,
                    tokens=AccessTokenSource(),
                    http=http,
                )
    except (
        StageError,
        ToolError,
        httpx.HTTPError,
        subprocess.CalledProcessError,
    ) as exc:
        print(f"stage {args.action} failed: {type(exc).__name__}: {exc}"[:600])
        return 1
    print(f"stage {args.action}: {count} files verified against checksums.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
