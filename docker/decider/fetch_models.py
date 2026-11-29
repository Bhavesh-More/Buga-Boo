"""Download one pinned model into /models/<role>/ and verify every file's SHA-256.

Stdlib only (run with ``python -I``). The revision must be a full 40-hex commit, never a branch.
A mismatch deletes the file and exits 1: the image build fails rather than ship an unverified
model. Files come from ``https://huggingface.co/<repo>/resolve/<revision>/<path>``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

LOG = logging.getLogger("fetch_models")
CHUNK = 1 << 20
ATTEMPTS = 3
REVISION = re.compile(r"^[0-9a-f]{40}$")
ONNX_FILE = "onnx/model.onnx"
SMALL_FILES = (
    "onnx/config.json",
    "onnx/tokenizer.json",
    "onnx/tokenizer_config.json",
    "onnx/special_tokens_map.json",
)
# SHA-256 of the small files at the pinned revisions (verified 2026-11-29).
SMALL_SHA256 = {
    "nli": {
        "config.json": "a68162c0b02cd39759732b33d26ee2868cb64701b0b9255fee4f55fd9d5609f4",
        "tokenizer.json": "bfead76cd475f67849a6710fdd16497f75732773e4d90e40d3b5bb5d3f031df9",
        "tokenizer_config.json": "f5a1a74a632c0e9225e09a21ddf60c2e70ef5d3bfc1f261a24fd8ddab27254d2",
        "special_tokens_map.json": "b2f1b2f15f29a6b6d9d6ea4eca1675d2c231a71477f151d48f79cc83a625ba21",
    },
    "inj": {
        "config.json": "3093743035223c46b1497a72e939e56fa0a50afbd7bafbf7eb8aad060b8d23f8",
        "tokenizer.json": "752fe5f0d5678ad563e1bd2ecc1ddf7a3ba7e2024d0ac1dba1a72975e26dff2f",
        "tokenizer_config.json": "77d3dd1a9c30397a06545251ed9274bd92e4a85feb98497eeed50c920f962274",
        "special_tokens_map.json": "b2f1b2f15f29a6b6d9d6ea4eca1675d2c231a71477f151d48f79cc83a625ba21",
    },
}


class HashMismatchError(Exception):
    pass


def download(url: str, target: Path) -> str:
    """Stream ``url`` to ``target`` in 1 MiB chunks; return the SHA-256 of what was written."""
    digest = hashlib.sha256()
    target.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "bugaboo-decider-build"})  # noqa: S310
    with urllib.request.urlopen(request, timeout=60) as resp, target.open("wb") as out:  # noqa: S310
        while chunk := resp.read(CHUNK):
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest()


def fetch_verified(url: str, target: Path, expected: str) -> None:
    last: Exception | None = None
    for attempt in range(1, ATTEMPTS + 1):
        try:
            got = download(url, target)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
            LOG.warning("attempt %d/%d for %s failed: %s", attempt, ATTEMPTS, target.name, exc)
            time.sleep(2**attempt)
            continue
        if got != expected:
            target.unlink(missing_ok=True)
            raise HashMismatchError(f"{target.name}: expected sha256 {expected}, got {got}")
        LOG.info("verified %s (%s)", target.name, got[:12])
        return
    raise RuntimeError(f"could not download {url}: {last}")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", choices=sorted(SMALL_SHA256), required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--onnx-sha256", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if not REVISION.match(args.revision):
        LOG.error(
            "revision must be a full 40-character lowercase hex commit, got %r", args.revision
        )
        return 1
    if not re.match(r"^[0-9a-f]{64}$", args.onnx_sha256):
        LOG.error("--onnx-sha256 must be 64 lowercase hex characters")
        return 1
    folder = args.out / args.role
    base = f"https://huggingface.co/{args.repo}/resolve/{args.revision}/"
    try:
        for path in SMALL_FILES:
            name = Path(path).name
            fetch_verified(base + path, folder / name, SMALL_SHA256[args.role][name])
        fetch_verified(base + ONNX_FILE, folder / "model.onnx", args.onnx_sha256)
    except (HashMismatchError, RuntimeError) as exc:
        LOG.error("%s", exc)  # noqa: TRY400 - a hash mismatch needs no traceback
        return 1
    (folder / "source.json").write_text(
        json.dumps(
            {
                "repo": args.repo,
                "revision": args.revision,
                "source_file": ONNX_FILE,
                "source_sha256": args.onnx_sha256,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
