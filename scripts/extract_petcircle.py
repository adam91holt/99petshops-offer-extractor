#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

from common import fetch_json, fetch_text, now_iso, polite_sleep

BASE = "https://www.petcircle.com.au"
API_BASE = "https://web.api.petcircle.com.au"

# Pet Circle's public web API is protected by Cloudflare and expects browser-like
# CORS request headers. These are read-only catalogue endpoints used by the site.
API_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-AU,en;q=0.9",
    "Accept-Encoding": "identity",
    "Origin": BASE,
    "Referer": f"{BASE}/",
    "Sec-Fetch-Site": "same-site",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Dest": "empty",
    "sec-ch-ua": '"Chromium";v="146", "Not-A.Brand";v="24", "Google Chrome";v="146"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
}


def slugify(value: str) -> str:
    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return value.strip("-")


def money_from_cents(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return round(float(value) / 100, 2)
    except (TypeError, ValueError):
        return None


def attrs_to_dict(attrs: list[dict[str, Any]] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for attr in attrs or []:
        key = attr.get("displayName") or attr.get("name")
        if key:
            out[str(key)] = attr.get("displayValue") or attr.get("value")
    return out


def public_catalogue_url(*, query: str | None, brand: str | None, page: int) -> str:
    if brand:
        path = f"/v1_1/browse/brand/{quote(slugify(brand))}"
    else:
        path = f"/v1_1/search/{quote(query or 'Royal Canin')}"
    sep = "?" if "?" not in path else "&"
    return f"{API_BASE}{path}{sep}page={page}"


def fetch_page(*, query: str | None, brand: str | None, page: int) -> dict[str, Any]:
    return fetch_json(public_catalogue_url(query=query, brand=brand, page=page), headers=API_HEADERS)


def normalise_variation(variation: dict[str, Any], fallback_url: str | None) -> dict[str, Any]:
    attrs = attrs_to_dict(variation.get("attributes"))
    return {
        "sku": variation.get("variation_id"),
        "name": variation.get("name"),
        "url": fallback_url,
        "image": variation.get("image_url"),
        "size": attrs.get("PackSize") or attrs.get("pack-size") or attrs.get("variant-dimension_pack-size"),
        "price": money_from_cents(variation.get("once_off_price")),
        "was_price": money_from_cents(variation.get("was_price")),
        "auto_delivery_price": money_from_cents(variation.get("ad_price")),
        "auto_delivery_incentive_price": money_from_cents(variation.get("autoDeliveryIncentivePrice")),
        "auto_delivery_percentage": variation.get("autoDeliveryPercentage"),
        "in_stock": variation.get("in_stock"),
        "status": variation.get("status"),
        "pet_type": variation.get("pet_type"),
        "storage_type": variation.get("storage_type"),
        "unit_weight": variation.get("unit_weight"),
        "promotion": variation.get("promotionBadges"),
        "attributes": attrs,
        "raw": variation,
    }


def normalise_product(item: dict[str, Any]) -> dict[str, Any]:
    url = item.get("url")
    if isinstance(url, str) and url.startswith("/"):
        url = f"{BASE}{url}"
    variants = [normalise_variation(v, url) for v in item.get("variations") or []]
    return {
        "group_id": item.get("id"),
        "group_sku": item.get("variation_id"),
        "group_name": item.get("name"),
        "brand": item.get("brand"),
        "brand_url": f"{BASE}{item.get('brandUrl')}" if item.get("brandUrl") else None,
        "category": item.get("category"),
        "url": url,
        "image": item.get("image_url"),
        "avg_rating": item.get("avg_rating"),
        "review_count": item.get("review_number"),
        "group_ids": item.get("group_ids"),
        "labels": item.get("labels"),
        "variants": variants,
        "offers": variants,
        "raw": item,
    }


def _jsonld_variant_map_from_html(html_text: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for raw in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html_text, re.I | re.S):
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        nodes = obj if isinstance(obj, list) else [obj]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            if node.get("@type") == "ProductGroup":
                variants = node.get("hasVariant") or []
            elif node.get("@type") == "Product":
                variants = [node]
            else:
                continue
            for variant in variants:
                sku = str(variant.get("sku") or "")
                if not sku:
                    continue
                offer = variant.get("offers") or {}
                out[sku] = {
                    "gtin": variant.get("gtin") or variant.get("gtin13") or variant.get("gtin14") or variant.get("gtin12"),
                    "size": variant.get("size"),
                    "jsonld_price": offer.get("price") if isinstance(offer, dict) else None,
                    "availability": offer.get("availability") if isinstance(offer, dict) else None,
                }
    return out


def enrich_gtins_with_playwright(products: list[dict[str, Any]], *, timeout_ms: int = 60000) -> int:
    """Fetch Pet Circle product detail pages and merge Schema.org GTINs by SKU."""
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # pragma: no cover - environment-specific
        raise RuntimeError("Python Playwright is required for Pet Circle GTIN enrichment") from exc

    enriched = 0
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(user_agent=API_HEADERS["User-Agent"], viewport={"width": 1440, "height": 1200})
        try:
            for product in products:
                url = product.get("url")
                if not url:
                    continue
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                page.wait_for_timeout(800)
                by_sku = _jsonld_variant_map_from_html(page.content())
                for variant in product.get("variants") or []:
                    extra = by_sku.get(str(variant.get("sku")))
                    if not extra:
                        continue
                    if extra.get("gtin") and not variant.get("gtin"):
                        variant["gtin"] = extra["gtin"]
                        enriched += 1
                    variant["size"] = variant.get("size") or extra.get("size")
                    variant["availability"] = extra.get("availability")
        finally:
            browser.close()
    return enriched


def extract(*, query: str | None, brand: str | None, limit: int | None, sleep: float) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    products: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    first_meta: dict[str, Any] = {}
    seen: set[str] = set()
    page = 1
    while True:
        try:
            data = fetch_page(query=query, brand=brand, page=page)
        except Exception as exc:
            errors.append({"page": page, "error": str(exc)})
            break
        if page == 1:
            first_meta = {
                "count": data.get("count"),
                "total_num_results": data.get("total_num_results"),
                "result_id": data.get("result_id"),
                "filters": data.get("filters"),
                "sort_options": data.get("sort_options"),
            }
        results = data.get("results") or []
        if not results:
            break
        for item in results:
            product = normalise_product(item)
            key = str(product.get("group_id") or product.get("url") or len(products))
            if key in seen:
                continue
            seen.add(key)
            products.append(product)
            if limit and len(products) >= limit:
                return products, first_meta, errors
        if len(results) < 20:
            break
        page += 1
        polite_sleep(sleep)
    return products, first_meta, errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract Pet Circle public catalogue/search products to structured JSON")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--query", default="Royal Canin", help="Search term, default: Royal Canin")
    group.add_argument("--brand", help="Brand browse filter, e.g. 'Royal Canin'")
    parser.add_argument("--limit", type=int, help="Limit product groups for smoke tests")
    parser.add_argument("--output", required=True, help="Output JSON path")
    parser.add_argument("--enrich-jsonld", action="store_true", help="Fetch detail pages with Playwright to add Schema.org GTIN/barcode data")
    parser.add_argument("--sleep", type=float, default=0.15, help="Delay between paginated API calls")
    args = parser.parse_args()

    products, meta, errors = extract(query=args.query, brand=args.brand, limit=args.limit, sleep=args.sleep)
    gtins_enriched = 0
    if args.enrich_jsonld and products:
        try:
            gtins_enriched = enrich_gtins_with_playwright(products)
        except Exception as exc:
            errors.append({"stage": "enrich_jsonld", "error": str(exc)})
    output = {
        "source": "petcircle",
        "generated_at": now_iso(),
        "api_base": API_BASE,
        "query": None if args.brand else args.query,
        "brand": args.brand,
        "limit": args.limit,
        "input_count": meta.get("count"),
        "total_num_results": meta.get("total_num_results"),
        "result_id": meta.get("result_id"),
        "count": len(products),
        "error_count": len(errors),
        "gtins_enriched": gtins_enriched,
        "errors": errors,
        "filters": meta.get("filters"),
        "sort_options": meta.get("sort_options"),
        "products": products,
    }
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"output": str(path), "count": len(products), "errors": len(errors)}, indent=2))
    return 0 if not errors else 2


if __name__ == "__main__":
    raise SystemExit(main())
