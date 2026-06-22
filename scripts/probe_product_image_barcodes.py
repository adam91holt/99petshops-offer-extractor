#!/usr/bin/env python3
from __future__ import annotations

import argparse
import io
import json
import re
import urllib.request
from pathlib import Path
from urllib.parse import urlparse, unquote
from typing import Any

from PIL import Image, ImageOps, ImageEnhance


GTINISH_RE = re.compile(r"(?<!\d)(?:\d{8}|\d{12}|\d{13}|\d{14})(?!\d)")


def valid_gtin(value: str | None) -> str | None:
    if not value:
        return None
    digits = "".join(ch for ch in value if ch.isdigit())
    if len(digits) not in {8, 12, 13, 14}:
        return None
    total = 0
    for idx, char in enumerate(reversed(digits[:-1]), start=1):
        total += int(char) * (3 if idx % 2 else 1)
    check = (10 - (total % 10)) % 10
    return digits if check == int(digits[-1]) else None


def filename_gtin_candidates(url: str) -> list[str]:
    """Return valid-check-digit numeric tokens from the image filename/path.

    These are weak candidates only: retailer image paths can contain GTIN-looking
    SKUs and asset IDs, so downstream code must corroborate before accepting.
    """
    path = unquote(urlparse(url).path)
    out: list[str] = []
    for token in GTINISH_RE.findall(path):
        gtin = valid_gtin(token)
        if gtin and gtin not in out:
            out.append(gtin)
    return out


def collect_images(data: dict[str, Any], limit: int) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    source = data.get("source") or "unknown"

    def add(url: Any, name: Any = None, sku: Any = None) -> None:
        if isinstance(url, str) and url.startswith("http") and len(rows) < limit:
            rows.append({"source": source, "url": url, "name": str(name or ""), "sku": str(sku or "")})

    for product in data.get("products") or []:
        add(product.get("image"), product.get("group_name") or product.get("title") or product.get("name") or product.get("matched_name"), product.get("sku") or product.get("object_id"))
        for key in ("variants", "offers"):
            for row in product.get(key) or []:
                if isinstance(row, dict):
                    add(row.get("image"), row.get("name") or product.get("group_name") or product.get("title"), row.get("sku"))
    return rows


def download(url: str) -> Image.Image | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "image/*,*/*"})
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = resp.read(8_000_000)
        return Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:
        return None


def variants(img: Image.Image) -> list[Image.Image]:
    outs = [img]
    # Retailer images are often small/front-on. Try simple transforms before
    # deciding this route is dead.
    gray = ImageOps.grayscale(img)
    outs.append(gray.convert("RGB"))
    outs.append(ImageEnhance.Contrast(gray).enhance(2.0).convert("RGB"))
    for scale in (2, 3):
        outs.append(img.resize((img.width * scale, img.height * scale)))
    return outs


def main() -> int:
    parser = argparse.ArgumentParser(description="Try decoding barcodes from product images")
    parser.add_argument("files", nargs="+")
    parser.add_argument("--limit-per-file", type=int, default=12)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    try:
        import zxingcpp
    except Exception as exc:
        raise SystemExit("Install zxing-cpp or run with: uv run --with zxing-cpp --with pillow python scripts/probe_product_image_barcodes.py ...") from exc

    results = []
    for file in args.files:
        data = json.loads(Path(file).read_text())
        for row in collect_images(data, args.limit_per_file):
            img = download(row["url"])
            decoded = []
            if img:
                for candidate in variants(img):
                    for result in zxingcpp.read_barcodes(candidate):
                        val = str(result.text)
                        if val not in decoded:
                            decoded.append(val)
            results.append({
                **row,
                "decoded": decoded,
                "filename_gtin_candidates": filename_gtin_candidates(row["url"]),
                "image_loaded": img is not None,
            })
    out = {
        "images_checked": len(results),
        "decoded_count": sum(bool(r["decoded"]) for r in results),
        "filename_candidate_count": sum(bool(r["filename_gtin_candidates"]) for r in results),
        "results": results,
    }
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({
        "output": str(path),
        "images_checked": out["images_checked"],
        "decoded_count": out["decoded_count"],
        "filename_candidate_count": out["filename_candidate_count"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
