#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

GTIN_KEYS = ("gtin", "barcode", "ean", "upc", "gtin8", "gtin12", "gtin13", "gtin14")


def valid_gtin(value: Any) -> str | None:
    if value is None:
        return None
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    if len(digits) not in {8, 12, 13, 14}:
        return None
    total = 0
    for idx, char in enumerate(reversed(digits[:-1]), start=1):
        total += int(char) * (3 if idx % 2 else 1)
    check = (10 - (total % 10)) % 10
    return digits if check == int(digits[-1]) else None


def row_gtins(row: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for key in GTIN_KEYS:
        value = row.get(key)
        if isinstance(value, list):
            values = value
        else:
            values = [value]
        for item in values:
            gtin = valid_gtin(item)
            if gtin and gtin not in out:
                out.append(gtin)
    for item in row.get("gtins") or []:
        gtin = valid_gtin(item)
        if gtin and gtin not in out:
            out.append(gtin)
    return out


def iter_rows(product: dict[str, Any]) -> list[dict[str, Any]]:
    # Prefer variants when present; several extractors expose offers as the same
    # list alias, and counting both doubles coverage. Add product name/context
    # without smearing product-level GTIN across every offer row.
    source_rows = product.get("variants") or product.get("offers") or []
    rows = []
    for row in source_rows:
        if isinstance(row, dict):
            contextual = {
                "_product_name": product.get("name") or product.get("group_name") or product.get("matched_name") or product.get("title"),
                "_product_gtins": product.get("gtins") or ([product.get("gtin")] if product.get("gtin") else []),
            }
            rows.append({**contextual, **row})
    return rows or [product]


def summarise(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text())
    source = data.get("source") or path.stem
    rows = []
    for product in data.get("products", []):
        if isinstance(product, dict):
            rows.extend(iter_rows(product))
    with_gtin = 0
    with_sku = 0
    examples = []
    for row in rows:
        gtins = row_gtins(row)
        if gtins:
            with_gtin += 1
            if len(examples) < 5:
                examples.append({
                    "name": row.get("name") or row.get("group_name") or row.get("matched_name") or row.get("title") or row.get("_product_name"),
                    "sku": row.get("sku"),
                    "gtins": gtins,
                })
        if row.get("sku"):
            with_sku += 1
    return {
        "source": source,
        "file": str(path),
        "products": len(data.get("products", [])),
        "rows": len(rows),
        "rows_with_true_gtin": with_gtin,
        "rows_with_sku": with_sku,
        "examples": examples,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Report true GTIN/barcode coverage in extractor JSON outputs")
    parser.add_argument("files", nargs="+", help="Extractor JSON files")
    parser.add_argument("--output", help="Optional JSON report path")
    args = parser.parse_args()

    report = {"sources": [summarise(Path(file)) for file in args.files]}
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
