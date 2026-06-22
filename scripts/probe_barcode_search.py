#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from common import fetch_json, fetch_text, now_iso

PETBARN_GRAPHQL = "https://mesh.petbarn.com.au/api/graphql"
PETSTOCK_ALGOLIA = "https://SAZG66NOPD-dsn.algolia.net/1/indexes/*/queries"
PETSTOCK_APP_ID = "SAZG66NOPD"
PETSTOCK_KEY = "38ef8ba1d407151e9ca1c95adaa8d598"
PETPOST_ALGOLIA = "https://GLT9BP6KCN-dsn.algolia.net/1/indexes/*/queries"
PETPOST_APP_ID = "GLT9BP6KCN"
PETPOST_KEY = "89a243df3d0fce6bab24de22de5f28be"
PETCIRCLE_API = "https://web.api.petcircle.com.au/v1_1/search/{query}?page=1"

PETBARN_SEARCH_QUERY = """
query SearchByBarcode($q: String!) {
  products(search: $q, pageSize: 10) {
    total_count
    items {
      __typename
      name
      sku
      url_key
      ... on ConfigurableProduct {
        variants {
          product {
            sku
            name
            url_key
            custom_attributesV2(filters: {attribute_code: {in: ["barcode", "gtin", "ean"]}}) {
              items { code ... on AttributeValue { value } }
            }
          }
        }
      }
    }
  }
}
"""


def valid_gtin(value: str | None) -> str | None:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) not in {8, 12, 13, 14}:
        return None
    total = 0
    for idx, char in enumerate(reversed(digits[:-1]), start=1):
        total += int(char) * (3 if idx % 2 else 1)
    check = (10 - (total % 10)) % 10
    return digits if check == int(digits[-1]) else None


def post_json(url: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0", **headers},
    )
    with urllib.request.urlopen(req, timeout=40) as resp:
        return json.loads(resp.read().decode("utf-8"))


def attrs_to_dict(node: dict[str, Any] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in ((node or {}).get("items") or []):
        if item.get("code"):
            out[item["code"]] = item.get("value")
    return out


def petbarn_lookup(gtin: str) -> dict[str, Any]:
    data = post_json(
        PETBARN_GRAPHQL,
        {"query": PETBARN_SEARCH_QUERY, "variables": {"q": gtin}},
        {"Origin": "https://www.petbarn.com.au", "Referer": "https://www.petbarn.com.au/"},
    )
    products = ((data.get("data") or {}).get("products") or {})
    matches = []
    for item in products.get("items") or []:
        for var in item.get("variants") or []:
            product = var.get("product") or {}
            attrs = attrs_to_dict(product.get("custom_attributesV2"))
            barcodes = [attrs.get("barcode"), attrs.get("gtin"), attrs.get("ean")]
            if gtin in [valid_gtin(v) for v in barcodes]:
                matches.append(
                    {
                        "name": product.get("name"),
                        "sku": product.get("sku"),
                        "url": f"https://www.petbarn.com.au/p/{product.get('url_key')}/{product.get('sku')}",
                        "barcode": gtin,
                    }
                )
        if not item.get("variants"):
            # Simple products can still be returned by text search; detailed barcode
            # extraction is handled by the main Petbarn extractor.
            if gtin in json.dumps(item):
                matches.append({"name": item.get("name"), "sku": item.get("sku"), "url": f"https://www.petbarn.com.au/p/{item.get('url_key')}", "barcode": gtin})
    return {"supported": bool(matches), "route": "Petbarn GraphQL products(search: GTIN)", "total_count": products.get("total_count"), "matches": matches}


def algolia_query(endpoint: str, app_id: str, key: str, origin: str, query: str, *, hits_per_page: int = 20, page: int = 0) -> dict[str, Any]:
    params = urllib.parse.urlencode({"query": query, "hitsPerPage": hits_per_page, "page": page})
    return post_json(
        endpoint,
        {"requests": [{"indexName": "product_prod", "params": params}]},
        {"x-algolia-api-key": key, "x-algolia-application-id": app_id, "Origin": origin},
    )["results"][0]


def petstock_direct_query(gtin: str) -> dict[str, Any]:
    result = algolia_query(PETSTOCK_ALGOLIA, PETSTOCK_APP_ID, PETSTOCK_KEY, "https://www.petstock.com.au", gtin, hits_per_page=5)
    return {"supported": bool(result.get("hits")), "route": "Petstock Algolia free-text query", "nbHits": result.get("nbHits"), "matches": [{"sku": h.get("sku"), "barcode": h.get("Barcode"), "name": h.get("title") or h.get("name")} for h in result.get("hits", [])[:5]]}


def petstock_barcode_scan(gtin: str, *, brand_query: str = "Royal Canin", max_pages: int = 15) -> dict[str, Any]:
    matches = []
    nb_hits = None
    for page in range(max_pages):
        result = algolia_query(PETSTOCK_ALGOLIA, PETSTOCK_APP_ID, PETSTOCK_KEY, "https://www.petstock.com.au", brand_query, hits_per_page=100, page=page)
        nb_hits = result.get("nbHits") if nb_hits is None else nb_hits
        for hit in result.get("hits") or []:
            if valid_gtin(hit.get("Barcode")) == gtin:
                matches.append({"sku": hit.get("sku"), "lineitem_sku": hit.get("Lineitem SKU"), "barcode": gtin, "name": hit.get("title") or hit.get("name"), "url": f"https://www.petstock.com.au/products/{hit.get('handle')}" if hit.get("handle") else None})
        if len(result.get("hits") or []) < 100:
            break
    return {"supported": bool(matches), "route": f"Petstock Algolia brand scan + Barcode match ({brand_query})", "nbHits": nb_hits, "matches": matches}


def petpost_direct_query(gtin: str) -> dict[str, Any]:
    result = algolia_query(PETPOST_ALGOLIA, PETPOST_APP_ID, PETPOST_KEY, "https://www.petpost.com.au", gtin, hits_per_page=5)
    return {"supported": bool(result.get("hits")), "route": "PetPost Algolia free-text query", "nbHits": result.get("nbHits"), "matches": [{"sku": h.get("sku"), "name": h.get("title") or h.get("name")} for h in result.get("hits", [])[:5]]}


def petcircle_direct_query(gtin: str) -> dict[str, Any]:
    url = PETCIRCLE_API.format(query=urllib.parse.quote(gtin))
    try:
        data = fetch_json(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-AU,en;q=0.9",
            "Accept-Encoding": "identity",
            "Origin": "https://www.petcircle.com.au",
            "Referer": "https://www.petcircle.com.au/",
            "Sec-Fetch-Site": "same-site",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
            "sec-ch-ua": '"Chromium";v="146", "Not-A.Brand";v="24", "Google Chrome";v="146"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
        })
    except Exception as exc:
        return {"supported": False, "route": "Pet Circle public search API", "error": str(exc), "matches": []}
    results = data.get("results") or []
    return {"supported": bool(results), "route": "Pet Circle public search API /v1_1/search/<GTIN>", "count": data.get("count"), "total_num_results": data.get("total_num_results"), "matches": [{"name": r.get("name"), "variation_id": r.get("variation_id"), "brand": r.get("brand")} for r in results[:5]]}


def petshops99_probe(gtin: str) -> dict[str, Any]:
    routes = []
    for param in ("keyword", "search", "q", "brandName"):
        url = f"https://99petshops.com.au/Search?{param}={urllib.parse.quote(gtin)}"
        try:
            text = fetch_text(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html"})
            blocked = "cf-turnstile" in text or "Cloudflare security challenge" in text
            routes.append({"param": param, "blocked": blocked, "bytes": len(text), "contains_gtin": gtin in text, "looks_like_results": "results from" in text and not blocked})
        except Exception as exc:
            routes.append({"param": param, "error": str(exc)})
    supported = any(r.get("looks_like_results") and r.get("contains_gtin") for r in routes)
    return {"supported": supported, "route": "99PetShops Search parameter probes", "routes": routes, "note": "Cloudflare/Turnstile is intermittent; browser form submit currently triggered Turnstile in parent run."}


def main() -> int:
    parser = argparse.ArgumentParser(description="Probe whether retailer search surfaces accept GTIN/barcode queries")
    parser.add_argument("gtins", nargs="+", help="GTIN/barcode values to test")
    parser.add_argument("--brand-query", default="Royal Canin", help="Brand query used for Petstock Barcode scan fallback")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    out = {"generated_at": now_iso(), "gtins": []}
    for raw in args.gtins:
        gtin = valid_gtin(raw)
        if not gtin:
            print(f"Skipping invalid GTIN: {raw}", file=sys.stderr)
            continue
        row = {"gtin": gtin, "retailers": {}}
        for name, fn in [
            ("petbarn", petbarn_lookup),
            ("petstock_direct_query", petstock_direct_query),
            ("petpost_direct_query", petpost_direct_query),
            ("petcircle_direct_query", petcircle_direct_query),
            ("99petshops_probe", petshops99_probe),
        ]:
            try:
                row["retailers"][name] = fn(gtin)
            except Exception as exc:
                row["retailers"][name] = {"supported": False, "error": str(exc)}
        try:
            row["retailers"]["petstock_barcode_scan"] = petstock_barcode_scan(gtin, brand_query=args.brand_query)
        except Exception as exc:
            row["retailers"]["petstock_barcode_scan"] = {"supported": False, "error": str(exc)}
        out["gtins"].append(row)

    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    summary = {
        "output": str(path),
        "gtins": len(out["gtins"]),
        "supported": {
            row["gtin"]: [name for name, data in row["retailers"].items() if data.get("supported")]
            for row in out["gtins"]
        },
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
