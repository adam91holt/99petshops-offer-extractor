#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

GTIN_KEYS = {"gtin", "gtins", "barcode", "barcodes", "upc", "ean"}
URL_KEYS = ("url", "resolved_url", "product_url", "shopify_product_js_url", "goto_url")
NAME_KEYS = ("name", "title", "group_name", "matched_name", "retailer_title")
SKU_KEYS = ("sku", "object_id", "product_master_id", "variant_id", "product_id")


def valid_gtin(value: str | None) -> str | None:
    if not value:
        return None
    digits = re.sub(r"[\s-]", "", str(value))
    if not re.fullmatch(r"\d{8}|\d{12}|\d{13}|\d{14}", digits):
        return None
    total = 0
    for idx, char in enumerate(reversed(digits[:-1]), start=1):
        total += int(char) * (3 if idx % 2 else 1)
    check = (10 - (total % 10)) % 10
    return digits if check == int(digits[-1]) else None


def gtins_from(obj: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for key, value in obj.items():
        if key.lower() not in GTIN_KEYS:
            continue
        values = value if isinstance(value, list) else [value]
        for item in values:
            gtin = valid_gtin(str(item))
            if gtin:
                out.add(gtin)
    ids = obj.get("merchant_identifiers")
    if isinstance(ids, dict):
        for key, value in ids.items():
            if key.lower() not in {"gtins", "upcs", "barcodes", "barcode", "upc", "ean"}:
                continue
            values = value if isinstance(value, list) else [value]
            for item in values:
                gtin = valid_gtin(str(item))
                if gtin:
                    out.add(gtin)
    return out


def first(obj: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if obj.get(key):
            return obj[key]
    return None


def rows_from_product(source: str, file: str, product: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    product_context = {
        "source": source,
        "file": file,
        "product_name": first(product, NAME_KEYS),
        "product_sku": first(product, SKU_KEYS),
        "product_url": first(product, URL_KEYS),
        "product_master_id": product.get("product_master_id"),
    }
    # Product-level row.
    if gtins_from(product):
        rows.append({
            **product_context,
            "row_type": "product",
            "name": product_context["product_name"],
            "sku": product_context["product_sku"],
            "url": product_context["product_url"],
            "gtins": sorted(gtins_from(product)),
            "price": product.get("price") or product.get("lowest_price"),
            "store": product.get("store"),
            "confidence": "product_gtin",
        })
    for child_key in ("variants", "offers"):
        for child in product.get(child_key) or []:
            if not isinstance(child, dict):
                continue
            child_gtins = gtins_from(child)
            if not child_gtins:
                continue
            url = first(child, URL_KEYS) or product_context["product_url"]
            rows.append({
                **product_context,
                "row_type": child_key[:-1],
                "name": first(child, NAME_KEYS) or product_context["product_name"],
                "sku": first(child, SKU_KEYS),
                "url": url,
                "gtins": sorted(child_gtins),
                "price": child.get("price") or child.get("member_price") or child.get("regular_price"),
                "store": child.get("store"),
                "confidence": "explicit_row_gtin",
                "merchant_identifiers": child.get("merchant_identifiers"),
            })
    return rows


def scan_file(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text())
    except Exception:
        return []
    source = data.get("source") or path.stem
    products = data.get("products") or []
    if not isinstance(products, list):
        return []
    rows: list[dict[str, Any]] = []
    for product in products:
        if isinstance(product, dict):
            rows.extend(rows_from_product(source, str(path), product))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Lookup extracted product/offer links by validated GTIN/barcode")
    parser.add_argument("gtin")
    parser.add_argument("files", nargs="*", help="JSON files to scan; defaults to data/*.json")
    parser.add_argument("--output")
    args = parser.parse_args()
    target = valid_gtin(args.gtin)
    if not target:
        raise SystemExit(f"Not a valid GTIN/check digit: {args.gtin}")
    files = [Path(p) for p in args.files] if args.files else sorted(Path("data").glob("*.json"))
    matches = []
    for path in files:
        for row in scan_file(path):
            if target in row.get("gtins", []):
                matches.append(row)
    # Dedupe by source/store/url/sku to keep the output readable.
    deduped = []
    seen = set()
    for row in matches:
        key = (row.get("source"), row.get("store"), row.get("url"), row.get("sku"), row.get("name"))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)
    out = {"gtin": target, "match_count": len(deduped), "matches": deduped}
    text = json.dumps(out, indent=2, ensure_ascii=False)
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(json.dumps({"output": str(path), "gtin": target, "match_count": len(deduped)}, indent=2))
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
