#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

from common import fetch_json, now_iso, polite_sleep

BASE = "https://www.petstock.com.au"
ALGOLIA_APP_ID = "SAZG66NOPD"
ALGOLIA_SEARCH_API_KEY = "38ef8ba1d407151e9ca1c95adaa8d598"
PRODUCT_INDEX = "product_prod"
ALGOLIA_QUERIES_ENDPOINT = f"https://{ALGOLIA_APP_ID}-dsn.algolia.net/1/indexes/*/queries"
PRODUCTS_GRAPHQL_ENDPOINT = "https://services.petspiration-group.io/api/products/graphql"


def valid_gtin(value: Any) -> str | None:
    """Return a true GTIN (8/12/13/14 digits, valid check digit) or None."""
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) not in (8, 12, 13, 14):
        return None
    nums = [int(ch) for ch in digits]
    total = 0
    for index, digit in enumerate(reversed(nums[:-1])):
        total += digit * (3 if index % 2 == 0 else 1)
    check_digit = (10 - (total % 10)) % 10
    return digits if check_digit == nums[-1] else None


PRODUCT_DETAIL_QUERY = """
query GetProductQuery($handle: String!, $warehouseCode: String) {
  productByHandle(handle: $handle, warehouseCode: $warehouseCode) {
    id
    handle
    title
    vendor
    images
    ingredients
    specifications
    tags
    variants {
      id
      sku
      price
      quantityAvailable
      inStockInNetwork
      dimension {
        weight
      }
      images
      selectedOptions {
        name
        value
      }
    }
  }
}
"""


def compact(value: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in value.items() if v is not None}


def product_url(handle: str | None) -> str | None:
    return f"{BASE}/products/{handle}" if handle else None


def algolia_search(query: str, *, brand: str | None, limit: int, page: int) -> dict[str, Any]:
    params: dict[str, Any] = {
        "query": query,
        "hitsPerPage": limit,
        "page": page,
        "clickAnalytics": "false",
    }
    if brand:
        params["facetFilters"] = json.dumps([[f"vendor:{brand}"]], separators=(",", ":"))

    payload = {"requests": [{"indexName": PRODUCT_INDEX, "params": urlencode(params)}]}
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


def product_detail(handle: str, *, warehouse_code: str | None = None) -> dict[str, Any] | None:
    """Fetch the public PDP GraphQL payload used by Petstock's browser app.

    This endpoint is unauthenticated and exposes detail-page product data such as
    Shopify product/variant IDs, public SKU, dimensions, images, ingredients,
    specifications and tags. During investigation it did not expose GTIN/EAN/UPC
    or barcode fields.
    """
    payload = {
        "query": PRODUCT_DETAIL_QUERY,
        "variables": {"handle": handle, "warehouseCode": warehouse_code},
    }
    headers = {
        "x-site-id": "1003",
        "x-correlation-id": str(uuid4()),
        "Origin": BASE,
        "Referer": f"{BASE}/products/{handle}",
    }
    data = fetch_json(PRODUCTS_GRAPHQL_ENDPOINT, payload, headers=headers)
    if data.get("errors"):
        raise RuntimeError(json.dumps(data, ensure_ascii=False))
    return ((data.get("data") or {}).get("productByHandle") or None)


def selected_option_value(variant: dict[str, Any], name: str) -> Any:
    for option in variant.get("selectedOptions") or []:
        if isinstance(option, dict) and option.get("name") == name:
            return option.get("value")
    return None


def merge_product_detail(product: dict[str, Any], detail: dict[str, Any]) -> dict[str, Any]:
    detail_variants = {
        variant.get("sku"): variant
        for variant in detail.get("variants") or []
        if isinstance(variant, dict) and variant.get("sku")
    }

    enriched_offers: list[dict[str, Any]] = []
    for offer in product.get("offers") or []:
        variant = detail_variants.get(offer.get("sku")) or {}
        enriched_offers.append(
            compact(
                {
                    **offer,
                    "variant_id": offer.get("variant_id") or variant.get("id"),
                    "detail_quantity_available": variant.get("quantityAvailable"),
                    "in_stock_in_network": variant.get("inStockInNetwork"),
                    "weight_kg": (variant.get("dimension") or {}).get("weight"),
                    "detail_images": variant.get("images"),
                    "detail_size": selected_option_value(variant, "Size"),
                    "detail_colour": selected_option_value(variant, "Colour"),
                }
            )
        )

    return compact(
        {
            **product,
            "detail_source": PRODUCTS_GRAPHQL_ENDPOINT,
            "detail_product_id": detail.get("id"),
            "detail_images": detail.get("images"),
            "ingredients": detail.get("ingredients"),
            "specifications": detail.get("specifications"),
            "detail_tags": detail.get("tags"),
            "offers": enriched_offers or product.get("offers"),
        }
    )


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
            "edr": variant.get("edr"),
        }
    )


def normalize_hit(hit: dict[str, Any]) -> dict[str, Any]:
    # Petstock's Algolia ``product_prod`` records expose a top-level ``Barcode``
    # field for the selected hit variant. Validate it before propagating: many
    # other public fields are internal Shopify/Petstock IDs that can be GTIN-
    # shaped by coincidence.
    gtin = valid_gtin(hit.get("Barcode"))
    gtin_sku = hit.get("Lineitem SKU") or hit.get("sku")

    variants = hit.get("otherVariantOptions") or []
    offers = [offer_from_variant(v, fallback=hit) for v in variants if isinstance(v, dict)]
    if gtin and gtin_sku:
        for offer in offers:
            if offer.get("sku") == gtin_sku:
                offer["gtin"] = gtin
                offer["barcode"] = gtin
    if not offers:
        offers = [
            compact(
                {
                    "sku": hit.get("sku"),
                    "gtin": gtin,
                    "barcode": gtin,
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
                    "edr": hit.get("edr"),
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
            "gtin": gtin,
            "barcode": gtin,
            "barcode_sku": gtin_sku if gtin else None,
            "size": hit.get("size"),
            "price": hit.get("price"),
            "original_price": hit.get("originalPrice"),
            "subscription_price": hit.get("subscriptionPrice"),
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
            "is_vet_product": hit.get("isVetProduct"),
            "is_clearance": hit.get("isClearance"),
            "created_at": hit.get("createdAt"),
            "offers": offers,
        }
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract Petstock public product search data to structured JSON")
    parser.add_argument("--query", help="Search query, e.g. 'Royal Canin'")
    parser.add_argument("--brand", help="Vendor/brand facet filter, e.g. 'Royal Canin'")
    parser.add_argument("--limit", type=int, default=25, help="Hits per page to fetch")
    parser.add_argument("--page", type=int, default=0, help="Zero-based Algolia result page")
    parser.add_argument("--output", required=True, help="Output JSON path")
    parser.add_argument("--sleep", type=float, default=0.0, help="Optional delay after fetch for polite batch usage")
    parser.add_argument(
        "--enrich-details",
        action="store_true",
        help="Fetch each product detail page's public GraphQL payload and merge exposed detail fields",
    )
    parser.add_argument(
        "--warehouse-code",
        help="Optional Petstock warehouse code to pass to the public product GraphQL detail endpoint",
    )
    args = parser.parse_args()

    query = args.query or args.brand or "Royal Canin"
    result = algolia_search(query, brand=args.brand, limit=args.limit, page=args.page)
    products = [normalize_hit(hit) for hit in result.get("hits") or []]
    detail_enriched = 0
    if args.enrich_details:
        enriched_products: list[dict[str, Any]] = []
        for product in products:
            handle = product.get("handle")
            if not handle:
                enriched_products.append(product)
                continue
            detail = product_detail(handle, warehouse_code=args.warehouse_code)
            if detail:
                product = merge_product_detail(product, detail)
                detail_enriched += 1
            enriched_products.append(product)
            polite_sleep(args.sleep)
        products = enriched_products
    else:
        polite_sleep(args.sleep)

    output = {
        "source": "petstock",
        "generated_at": now_iso(),
        "base_url": BASE,
        "endpoint": ALGOLIA_QUERIES_ENDPOINT,
        "detail_endpoint": PRODUCTS_GRAPHQL_ENDPOINT if args.enrich_details else None,
        "detail_enriched_count": detail_enriched if args.enrich_details else None,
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
        "products": products,
    }
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
    print(
        json.dumps(
            {
                "output": str(path),
                "count": len(products),
                "total_hits": result.get("nbHits"),
                "detail_enriched_count": detail_enriched if args.enrich_details else None,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
