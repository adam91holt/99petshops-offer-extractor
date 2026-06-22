#!/usr/bin/env python3
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from common import fetch_json, fetch_text, now_iso, polite_sleep

SITEMAP_INDEX = "https://www.petbarn.com.au/media/sitemap/au/sitemap.xml"
GRAPHQL_ENDPOINT = "https://mesh.petbarn.com.au/api/graphql"

PRODUCT_QUERY = """
query ProductByUrlKey($urlKey: String!) {
  products(filter: { url_key: { eq: $urlKey } }, pageSize: 1) {
    total_count
    items {
      __typename
      name
      sku
      url_key
      meta_description
      image { url }
      thumbnail { url }
      price_product_info { price regular_price member_price repeat_price member_saving }
      price_range { minimum_price { final_price { value } } }
      custom_attributesV2(filters: {attribute_code: {in: ["brand_filter", "size", "product_category", "sub_category", "pet", "life_stage", "flavour"]}}) {
        items { code ... on AttributeValue { value } }
      }
      ... on ConfigurableProduct {
        variants {
          is_default
          product {
            __typename
            id
            sku
            uid
            name
            url_key
            meta_description
            image { url }
            thumbnail { url }
            price_product_info { price regular_price member_price repeat_price member_saving }
            price_per_unit { final_price member_price regular_price repeat_delivery }
            custom_attributesV2(filters: {attribute_code: {in: ["barcode", "gtin", "ean", "size", "swatch_display_text", "brand_filter", "product_category", "sub_category", "pet", "life_stage", "flavour"]}}) {
              items { code ... on AttributeValue { value } }
            }
          }
          attributes { code uid }
        }
      }
    }
  }
}
"""


def sitemap_urls() -> list[str]:
    index = fetch_text(SITEMAP_INDEX)
    child_maps = re.findall(r"<loc>(.*?)</loc>", index)
    product_urls: list[str] = []
    for child in child_maps:
        if "advice" in child:
            continue
        text = fetch_text(child)
        product_urls.extend(u for u in re.findall(r"<loc>(.*?)</loc>", text) if "/p/" in u)
    # stable de-dupe
    return list(dict.fromkeys(html.unescape(u) for u in product_urls))


def url_key_from_url(url: str) -> str | None:
    path = urlparse(url).path.strip("/")
    parts = path.split("/")
    if len(parts) < 2 or parts[0] != "p":
        return None
    # /p/product-url-key or /p/product-url-key/SKU
    return parts[1]


def attrs_to_dict(node: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for item in ((node or {}).get("items") or []):
        out[item.get("code")] = item.get("value")
    return out


def price_info(node: dict[str, Any] | None) -> dict[str, Any]:
    info = node or {}
    return {
        "price": info.get("price"),
        "regular_price": info.get("regular_price"),
        "member_price": info.get("member_price"),
        "repeat_price": info.get("repeat_price"),
        "member_saving": info.get("member_saving"),
    }


def jsonld_variants(url: str) -> dict[str, dict[str, Any]]:
    """Extract Schema.org variant metadata keyed by SKU from a Petbarn product page."""
    text = fetch_text(url)
    out: dict[str, dict[str, Any]] = {}
    for raw in re.findall(r'<script type="application/ld\+json">(.*?)</script>', text, re.S):
        try:
            obj = json.loads(html.unescape(raw))
        except json.JSONDecodeError:
            continue
        if obj.get("@type") == "ProductGroup":
            variants = obj.get("hasVariant") or []
        elif obj.get("@type") == "Product":
            variants = [obj]
        else:
            continue
        for variant in variants:
            sku = str(variant.get("sku") or "")
            if not sku:
                continue
            offer = variant.get("offers") or {}
            out[sku] = {
                "gtin": variant.get("gtin") or variant.get("gtin13") or variant.get("gtin14"),
                "size": variant.get("size"),
                "jsonld_price": offer.get("price"),
                "availability": offer.get("availability"),
            }
    return out


def product_by_url_key(url_key: str, *, enrich_jsonld: bool = False) -> dict[str, Any] | None:
    payload = {"query": PRODUCT_QUERY, "variables": {"urlKey": url_key}}
    data = fetch_json(
        GRAPHQL_ENDPOINT,
        payload,
        headers={"Origin": "https://www.petbarn.com.au", "Referer": "https://www.petbarn.com.au/"},
    )
    if data.get("errors"):
        raise RuntimeError(json.dumps(data["errors"], ensure_ascii=False))
    items = (((data.get("data") or {}).get("products") or {}).get("items") or [])
    if not items:
        return None
    item = items[0]
    product_url = f"https://www.petbarn.com.au/p/{item.get('url_key')}"
    jsonld_by_sku = jsonld_variants(product_url) if enrich_jsonld else {}
    group_attrs = attrs_to_dict(item.get("custom_attributesV2"))
    variants = []
    if item.get("__typename") == "ConfigurableProduct":
        for var in item.get("variants") or []:
            product = var.get("product") or {}
            attrs = attrs_to_dict(product.get("custom_attributesV2"))
            ppu = product.get("price_per_unit") or {}
            sku = product.get("sku")
            extra = jsonld_by_sku.get(str(sku), {})
            variants.append(
                {
                    "sku": sku,
                    "name": product.get("name"),
                    "url": f"https://www.petbarn.com.au/p/{product.get('url_key')}/{product.get('sku')}",
                    "url_key": product.get("url_key"),
                    "gtin": attrs.get("gtin") or attrs.get("ean") or attrs.get("barcode") or extra.get("gtin"),
                    "size": attrs.get("size") or attrs.get("swatch_display_text") or extra.get("size"),
                    "availability": extra.get("availability"),
                    "is_default": bool(var.get("is_default")),
                    "image": ((product.get("image") or {}).get("url") or (product.get("thumbnail") or {}).get("url")),
                    **price_info(product.get("price_product_info")),
                    "unit_price": ppu,
                    "attributes": attrs,
                }
            )
    else:
        attrs = attrs_to_dict(item.get("custom_attributesV2"))
        sku = item.get("sku")
        extra = jsonld_by_sku.get(str(sku), {})
        variants.append(
            {
                "sku": sku,
                "name": item.get("name"),
                "url": product_url,
                "url_key": item.get("url_key"),
                "gtin": attrs.get("gtin") or attrs.get("ean") or attrs.get("barcode") or extra.get("gtin"),
                "size": attrs.get("size") or attrs.get("swatch_display_text") or extra.get("size"),
                "availability": extra.get("availability"),
                "is_default": True,
                "image": ((item.get("image") or {}).get("url") or (item.get("thumbnail") or {}).get("url")),
                **price_info(item.get("price_product_info")),
                "attributes": attrs,
            }
        )
    return {
        "type": item.get("__typename"),
        "group_name": item.get("name"),
        "group_sku": item.get("sku"),
        "url": product_url,
        "url_key": item.get("url_key"),
        "description": item.get("meta_description"),
        "image": ((item.get("image") or {}).get("url") or (item.get("thumbnail") or {}).get("url")),
        "attributes": group_attrs,
        "variants": variants,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract Petbarn catalogue products to structured JSON")
    parser.add_argument("--brand", help="Case-insensitive filter on URL/name, e.g. 'Royal Canin'")
    parser.add_argument("--limit", type=int, help="Limit product groups for smoke tests")
    parser.add_argument("--output", required=True, help="Output JSON path")
    parser.add_argument("--enrich-jsonld", action="store_true", help="Fetch product pages too, to add GTIN/size/availability from Schema.org JSON-LD")
    parser.add_argument("--sleep", type=float, default=0.15, help="Delay between products")
    args = parser.parse_args()

    urls = sitemap_urls()
    if args.brand:
        needle = args.brand.lower().replace(" ", "-")
        urls = [u for u in urls if needle in u.lower() or args.brand.lower() in u.lower()]
    if args.limit:
        urls = urls[: args.limit]

    products = []
    errors = []
    for idx, url in enumerate(urls, 1):
        key = url_key_from_url(url)
        if not key:
            continue
        try:
            product = product_by_url_key(key, enrich_jsonld=args.enrich_jsonld)
            if product:
                products.append(product)
        except Exception as exc:  # keep batch artifact useful
            errors.append({"url": url, "error": str(exc)})
        polite_sleep(args.sleep)
        if idx % 25 == 0:
            print(f"processed {idx}/{len(urls)}", file=sys.stderr)

    output = {
        "source": "petbarn",
        "generated_at": now_iso(),
        "sitemap": SITEMAP_INDEX,
        "brand_filter": args.brand,
        "input_url_count": len(urls),
        "count": len(products),
        "error_count": len(errors),
        "errors": errors,
        "products": products,
    }
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"output": str(path), "count": len(products), "errors": len(errors)}, indent=2))
    return 0 if not errors else 2


if __name__ == "__main__":
    raise SystemExit(main())
