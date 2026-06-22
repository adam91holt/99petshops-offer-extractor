#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from common import fetch_json, now_iso, polite_sleep

BASE = "https://www.petpost.com.au"
ALGOLIA_APP_ID = "GLT9BP6KCN"
ALGOLIA_SEARCH_API_KEY = "89a243df3d0fce6bab24de22de5f28be"
PRODUCT_INDEX = "product_prod"
ALGOLIA_QUERIES_ENDPOINT = f"https://{ALGOLIA_APP_ID}-dsn.algolia.net/1/indexes/*/queries"
PETSTOCK_APP_ID = "SAZG66NOPD"
PETSTOCK_SEARCH_API_KEY = "38ef8ba1d407151e9ca1c95adaa8d598"
PETSTOCK_OBJECT_ENDPOINT = f"https://{PETSTOCK_APP_ID}-dsn.algolia.net/1/indexes/product_prod"


def compact(value: dict[str, Any]) -> dict[str, Any]:
    """Drop keys whose values are None so the JSON stays readable."""
    return {k: v for k, v in value.items() if v is not None}


def product_url(handle: str | None) -> str | None:
    return f"{BASE}/products/{handle}" if handle else None


def valid_gtin(value: Any) -> str | None:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) not in {8, 12, 13, 14}:
        return None
    total = 0
    for idx, char in enumerate(reversed(digits[:-1]), start=1):
        total += int(char) * (3 if idx % 2 else 1)
    check = (10 - (total % 10)) % 10
    return digits if check == int(digits[-1]) else None


def algolia_search(query: str, *, brand: str | None, limit: int, page: int) -> dict[str, Any]:
    params: dict[str, Any] = {
        "query": query,
        "hitsPerPage": limit,
        "page": page,
        "clickAnalytics": "false",
    }
    # PetPost's public search UI uses the public Algolia search-only key above.
    # For --brand, keep the text query broad but also ask Algolia to match the
    # vendor facet when available. If the facet ever changes, Algolia simply
    # returns no hits rather than causing any write-side effect.
    if brand:
        params["facetFilters"] = json.dumps([[f"vendor:{brand}"]], separators=(",", ":"))

    payload = {
        "requests": [
            {
                "indexName": PRODUCT_INDEX,
                "params": urlencode(params),
            }
        ]
    }
    headers = {
        "x-algolia-api-key": ALGOLIA_SEARCH_API_KEY,
        "x-algolia-application-id": ALGOLIA_APP_ID,
        "Origin": BASE,
        "Referer": f"{BASE}/search",
    }
    data = fetch_json(ALGOLIA_QUERIES_ENDPOINT, payload, headers=headers)
    results = data.get("results") or []
    if not results:
        raise RuntimeError("Algolia response did not include any results")
    result = results[0]
    if "message" in result and "hits" not in result:
        raise RuntimeError(json.dumps(result, ensure_ascii=False))
    return result


def petstock_object_by_sku(sku: str) -> dict[str, Any] | None:
    """Fetch a Petstock Algolia record by shared Petspiration objectID/SKU.

    Petstock and PetPost share many numeric catalogue SKUs/objectIDs. Petstock's
    record often includes a public `Barcode` while PetPost's own record does not,
    so this is a read-only bridge for PetPost GTIN enrichment.
    """
    url = f"{PETSTOCK_OBJECT_ENDPOINT}/{sku}"
    headers = {
        "x-algolia-api-key": PETSTOCK_SEARCH_API_KEY,
        "x-algolia-application-id": PETSTOCK_APP_ID,
        "Origin": "https://www.petstock.com.au",
        "Referer": "https://www.petstock.com.au/search",
    }
    try:
        return fetch_json(url, headers=headers)
    except Exception:
        return None


def enrich_from_petstock_barcodes(products: list[dict[str, Any]]) -> int:
    enriched = 0
    cache: dict[str, dict[str, Any] | None] = {}
    for product in products:
        for offer in product.get("offers") or []:
            sku = str(offer.get("sku") or "")
            if not sku:
                continue
            if sku not in cache:
                cache[sku] = petstock_object_by_sku(sku)
            record = cache.get(sku) or {}
            gtin = valid_gtin(record.get("Barcode"))
            if not gtin:
                continue
            offer["gtin"] = gtin
            offer["barcode"] = gtin
            offer["barcode_source"] = "petstock_algolia_shared_sku"
            product.setdefault("gtins", [])
            if gtin not in product["gtins"]:
                product["gtins"].append(gtin)
            if not product.get("gtin"):
                product["gtin"] = gtin
            enriched += 1
    return enriched


def offer_from_variant(variant: dict[str, Any], *, fallback: dict[str, Any]) -> dict[str, Any]:
    return compact(
        {
            "variant_id": variant.get("id"),
            "sku": variant.get("sku"),
            "size": variant.get("size"),
            "colour": variant.get("colour"),
            "price": variant.get("price"),
            "original_price": variant.get("originalPrice"),
            "subscription_price": variant.get("subscriptionPrice"),
            "discount_applied": variant.get("discountApplied"),
            "price_drop_available": variant.get("priceDropAvailable"),
            "stock_available": variant.get("stockAvailable"),
            "stock_available_online": variant.get("stockAvailableOnline"),
            "subscription_available": variant.get("subscriptionAvailable"),
            "allow_home_delivery": fallback.get("allowHomeDelivery"),
            "allow_click_and_collect": fallback.get("allowClickAndCollect"),
            "image": variant.get("image") or fallback.get("image"),
            "loyalties": variant.get("loyalties"),
            "loyalty_earning_rates": variant.get("loyaltyEarningRates"),
        }
    )


def normalize_hit(hit: dict[str, Any]) -> dict[str, Any]:
    variants = hit.get("otherVariantOptions") or []
    offers = [offer_from_variant(v, fallback=hit) for v in variants if isinstance(v, dict)]
    if not offers:
        offers = [
            compact(
                {
                    "sku": hit.get("sku"),
                    "size": hit.get("size"),
                    "colour": hit.get("colour"),
                    "price": hit.get("price"),
                    "original_price": hit.get("originalPrice"),
                    "subscription_price": hit.get("subscriptionPrice"),
                    "discount_applied": hit.get("discountApplied"),
                    "price_drop_available": hit.get("priceDropAvailable"),
                    "stock_available": hit.get("stockAvailable"),
                    "stock_available_online": hit.get("stockAvailableOnline"),
                    "subscription_available": hit.get("subscriptionAvailable"),
                    "allow_home_delivery": hit.get("allowHomeDelivery"),
                    "allow_click_and_collect": hit.get("allowClickAndCollect"),
                    "image": hit.get("image"),
                    "loyalties": hit.get("loyalties"),
                    "loyalty_earning_rates": hit.get("loyaltyEarningRates"),
                }
            )
        ]

    return compact(
        {
            "object_id": hit.get("objectID"),
            "title": hit.get("title"),
            "vendor": hit.get("vendor"),
            "handle": hit.get("handle"),
            "url": product_url(hit.get("handle")),
            "description": hit.get("description"),
            "image": hit.get("image"),
            "sku": hit.get("sku"),
            "size": hit.get("size"),
            "price": hit.get("price"),
            "original_price": hit.get("originalPrice"),
            "stock_available": hit.get("stockAvailable"),
            "stock_available_online": hit.get("stockAvailableOnline"),
            "subscription_available": hit.get("subscriptionAvailable"),
            "has_multiple_variants": hit.get("hasMultipleVariants"),
            "review_count": hit.get("reviewCount"),
            "review_average": hit.get("reviewAverage"),
            "categories": hit.get("categories"),
            "product_category": hit.get("productCategory"),
            "product_class": hit.get("productClass"),
            "product_group": hit.get("productGroup"),
            "product_food_type": hit.get("productFoodType"),
            "tags": hit.get("tags"),
            "created_at": hit.get("createdAt"),
            "offers": offers,
        }
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract PetPost public product search data to structured JSON")
    parser.add_argument("--query", help="Search query, e.g. 'Royal Canin'")
    parser.add_argument("--brand", help="Vendor/brand facet filter, e.g. 'Royal Canin'")
    parser.add_argument("--limit", type=int, default=25, help="Hits per page to fetch")
    parser.add_argument("--page", type=int, default=0, help="Zero-based Algolia result page")
    parser.add_argument("--output", required=True, help="Output JSON path")
    parser.add_argument("--sleep", type=float, default=0.0, help="Optional delay after fetch for polite batch usage")
    parser.add_argument("--enrich-petstock-barcodes", action="store_true", help="Use shared Petstock/PetPost objectID/SKU to copy validated Petstock Algolia Barcode values into PetPost offers")
    args = parser.parse_args()

    query = args.query or args.brand or "Royal Canin"
    result = algolia_search(query, brand=args.brand, limit=args.limit, page=args.page)
    products = [normalize_hit(hit) for hit in result.get("hits") or []]
    petstock_barcode_enriched_count = enrich_from_petstock_barcodes(products) if args.enrich_petstock_barcodes else 0
    polite_sleep(args.sleep)

    output = {
        "source": "petpost",
        "generated_at": now_iso(),
        "base_url": BASE,
        "endpoint": ALGOLIA_QUERIES_ENDPOINT,
        "index": PRODUCT_INDEX,
        "query": query,
        "brand_filter": args.brand,
        "page": args.page,
        "limit": args.limit,
        "count": len(products),
        "total_hits": result.get("nbHits"),
        "total_pages": result.get("nbPages"),
        "processing_time_ms": result.get("processingTimeMS"),
        "query_id": result.get("queryID"),
        "petstock_barcode_enriched_count": petstock_barcode_enriched_count,
        "products": products,
    }

    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"output": str(path), "count": len(products), "total_hits": result.get("nbHits"), "petstock_barcode_enriched_count": petstock_barcode_enriched_count}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
