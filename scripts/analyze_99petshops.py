#!/usr/bin/env python3
from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path
from urllib.parse import urlparse


def main() -> int:
    parser = argparse.ArgumentParser(description="Summarise 99PetShops outbound merchant GTIN/identifier enrichment")
    parser.add_argument("file")
    parser.add_argument("--output")
    args = parser.parse_args()

    data = json.loads(Path(args.file).read_text())
    rows = []
    source_counts = collections.Counter()
    store_counts = collections.defaultdict(lambda: collections.Counter())
    gtin_counts = collections.Counter()
    domain_counts = collections.Counter()
    errors = collections.Counter()
    merchant_identifier_offers = 0
    for product in data.get("products") or []:
        for offer in product.get("offers") or []:
            gtins = offer.get("gtins") or ([offer.get("gtin")] if offer.get("gtin") else [])
            ids = offer.get("merchant_identifiers") or {}
            store = offer.get("store") or "unknown"
            domain = urlparse(offer.get("resolved_url") or "").netloc or "unresolved"
            if ids:
                merchant_identifier_offers += 1
            if offer.get("gtin_source"):
                source_counts[offer["gtin_source"]] += 1
            if offer.get("detail_error"):
                errors[offer["detail_error"]] += 1
            if offer.get("shopify_product_js_error"):
                errors["shopify_product_js_error"] += 1
            domain_counts[domain] += 1
            for gtin in gtins:
                gtin_counts[str(gtin)] += 1
            store_counts[store]["offers"] += 1
            if gtins:
                store_counts[store]["gtin_offers"] += 1
            if ids:
                store_counts[store]["identifier_offers"] += 1
            if offer.get("detail_error") or offer.get("shopify_product_js_error"):
                store_counts[store]["error_offers"] += 1
            rows.append({
                "product_master_id": product.get("product_master_id"),
                "matched_name": product.get("matched_name"),
                "store": store,
                "price": offer.get("price"),
                "domain": domain,
                "gtins": gtins,
                "gtin_source": offer.get("gtin_source"),
                "merchant_identifiers": ids,
                "error": offer.get("detail_error") or offer.get("shopify_product_js_error"),
                "resolved_url": offer.get("resolved_url"),
            })
    out = {
        "source": "99petshops_analysis",
        "input": args.file,
        "products": len(data.get("products") or []),
        "offers": len(rows),
        "offers_with_gtins": sum(bool(r["gtins"]) for r in rows),
        "offers_with_merchant_identifiers": merchant_identifier_offers,
        "gtin_counts": dict(gtin_counts.most_common()),
        "gtin_source_counts": dict(source_counts.most_common()),
        "domain_counts": dict(domain_counts.most_common()),
        "error_counts": dict(errors.most_common()),
        "store_counts": {store: dict(counts) for store, counts in sorted(store_counts.items())},
        "rows": rows,
    }
    text = json.dumps(out, indent=2, ensure_ascii=False)
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(json.dumps({
            "output": str(path),
            "offers": out["offers"],
            "offers_with_gtins": out["offers_with_gtins"],
            "offers_with_merchant_identifiers": out["offers_with_merchant_identifiers"],
        }, indent=2))
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
