"""Quantize each downloaded model to int8 (dynamic) and write /models/manifest.json.

Build-time only (needs ``onnx`` from the ``decider-build`` extra). The manifest records, for
every model, the pinned source (repo, revision, SHA-256) and the SHA-256 of the file that is
actually served; the service refuses to start if a served file does not match it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from pathlib import Path

from onnxruntime.quantization import QuantType, quantize_dynamic

LOG = logging.getLogger("quantize")
ROLES = ("nli", "inj")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prepare(folder: Path, *, keep_fp32: bool) -> dict[str, str]:
    source = json.loads((folder / "source.json").read_text())
    fp32 = folder / "model.onnx"
    if keep_fp32:
        served, quantization = fp32, "fp32"
    else:
        # Not used by the image (it serves fp32: int8 answers differed on the container's CPU).
        served, quantization = folder / "model.int8.onnx", "int8-dynamic-matmul-per-channel"
        # Only the MatMul weights, per channel. The default (every op, per tensor) also
        # quantizes DeBERTa's embedding Gathers and destroyed the injection model: a textbook
        # injection scored 0.075 instead of fp32's 1.000. MatMul-only per-channel matched fp32
        # on every probe (docs/decisions.md, features 0 and 1).
        quantize_dynamic(
            model_input=str(fp32),
            model_output=str(served),
            op_types_to_quantize=["MatMul"],
            per_channel=True,
            weight_type=QuantType.QInt8,
        )
        fp32.unlink()
    LOG.info("%s: %s is %.1f MB", folder.name, served.name, served.stat().st_size / 1e6)
    return {
        "role": folder.name,
        "repo": source["repo"],
        "revision": source["revision"],
        "source_file": source["source_file"],
        "source_sha256": source["source_sha256"],
        "served_file": served.name,
        "served_sha256": sha256(served),
        "quantization": quantization,
    }


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--keep-fp32", action="store_true")
    args = parser.parse_args(argv)
    models = [prepare(args.models / role, keep_fp32=args.keep_fp32) for role in ROLES]
    (args.models / "manifest.json").write_text(json.dumps({"models": models}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
