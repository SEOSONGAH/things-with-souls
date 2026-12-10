"""Download pinned official Ultralytics segmentation weights for local inference.

This setup-only command downloads model assets; it never sends camera images.
The runtime Segmenter refuses missing weights instead of downloading implicitly.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import urllib.request
import zipfile


ROOT = Path(__file__).resolve().parent
MODEL_SPECS = {
    "yoloe": {
        "filename": "yoloe-26n-seg-pf.pt",
        "url": "https://github.com/ultralytics/assets/releases/download/v8.4.0/yoloe-26n-seg-pf.pt",
        "sha256": "ae805a9ac11c85214588b32da8248d68a516e1d071465e1e86a03cbfadb66ba7",
    },
    "yolo11": {
        "filename": "yolo11n-seg.pt",
        "url": "https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n-seg.pt",
        "sha256": "55ed65c56c91713d23e8402371c6c49a6fd84f257f7dce452e8d70e41dcbe152",
    },
}


def _validate(path: Path, expected_hash: str | None) -> str:
    if path.stat().st_size < 1_000_000 or not zipfile.is_zipfile(path):
        raise RuntimeError(f"Downloaded file is not the expected PyTorch model archive: {path.name}")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if expected_hash and digest != expected_hash:
        raise RuntimeError(f"SHA256 mismatch for {path.name}: expected {expected_hash}, received {digest}")
    return digest


def prepare_model(name: str, destination: Path = ROOT / "models", *, force=False) -> dict:
    spec = MODEL_SPECS[name]
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    target = destination / spec["filename"]
    downloaded = False
    if not target.exists() or force:
        partial = target.with_name(target.name + f".{os.getpid()}.part")
        request = urllib.request.Request(spec["url"], headers={"User-Agent": "Gemini-RGB-Prototype/1.0"})
        print(f"Downloading official model: {spec['filename']}", flush=True)
        try:
            with urllib.request.urlopen(request, timeout=45) as response, partial.open("wb") as output:
                if response.status != 200:
                    raise RuntimeError(f"Model download returned HTTP {response.status}")
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
            digest = _validate(partial, spec["sha256"])
            partial.replace(target)
            downloaded = True
        finally:
            if partial.exists():
                partial.unlink()
    else:
        digest = _validate(target, spec["sha256"])
    record = {"model": spec["filename"], "official_asset_url": spec["url"],
              "sha256": digest, "size_bytes": target.stat().st_size,
              "checked_at_utc": datetime.now(timezone.utc).isoformat(),
              "downloaded_this_run": downloaded,
              "expected_hash_verified": spec["sha256"] is not None}
    manifest = target.with_suffix(target.suffix + ".download.json")
    manifest.write_text(json.dumps(record, indent=2), encoding="utf-8")
    print(json.dumps(record, indent=2), flush=True)
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=("yoloe", "yolo11", "all"), default="yolo11")
    parser.add_argument("--destination", type=Path, default=ROOT / "models")
    parser.add_argument("--force", action="store_true", help="Replace an existing model using the official asset")
    args = parser.parse_args(argv)
    names = tuple(MODEL_SPECS) if args.model == "all" else (args.model,)
    for name in names:
        prepare_model(name, args.destination, force=args.force)


if __name__ == "__main__":
    main()
