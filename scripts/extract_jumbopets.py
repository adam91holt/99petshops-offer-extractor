#!/usr/bin/env python3
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urljoin, urlparse

from common import fetch_text, now_iso, polite_sleep

BASE = "https://www.jumbopets.com.au"
DEFAULT_BRAND = "Royal Canin"

HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    value = re.sub(r"<script\b.*?</script>", " ", value, flags=re.I | re.S)
    value = re.sub(r"<style\b.*?</style>", " ", value, flags=re.I | re.S)
    value = re.sub(r"<[^>]+>", " ", value)
    return " ".join(html.unescape(value).split()) or None


def to_float(value: str | None) -> float | None:
    if not value:
        return None
    value = html.unescape(value).strip().replace("$", "").replace(",", "")
    try:
        return float(value)
    except ValueError:
        return None


def absolute_url(url: str | None) -> str | None:
    if not url:
        return None
    return urljoin(BASE, html.unescape(url.strip()))


def product_key(url: str | None) -> str | None:
    if not url:
        return None
    name = Path(urlparse(url).path).name
    return name.removesuffix(".html") if name else None


def valid_gtin(value: Any) -> str | None:
    """Return a true-looking GTIN (8/12/13/14 digits, valid check digit) or None.

    Jumbo's X-Cart theme currently emits internal SKUs such as ``CFRC11275`` in
    ``gtin8`` fields. Do not propagate those as barcodes.
    """
    if value is None:
        return None
    digits = re.sub(r"[\s-]", "", str(value).strip())
    if not re.fullmatch(r"\d{8}|\d{12}|\d{13}|\d{14}", digits):
        return None
    total = 0
    body = digits[:-1]
    # GTIN check digit is calculated from the right with alternating 3/1 weights.
    for idx, char in enumerate(reversed(body), start=1):
        total += int(char) * (3 if idx % 2 else 1)
    check = (10 - (total % 10)) % 10
    return digits if check == int(digits[-1]) else None


def first_valid_gtin(*values: Any) -> str | None:
    for value in values:
        gtin = valid_gtin(value)
        if gtin:
            return gtin
    return None


def source_url_for(query: str | None, brand: str | None) -> tuple[str, str]:
    """Return (mode, url) for a public category/brand page or search page."""
    if brand:
        brand_url = discover_brand_url(brand)
        if brand_url:
            return "brand", brand_url
        # X-Cart accepts this public GET search endpoint; no login/cart mutation involved.
        return "brand_search", f"{BASE}/search.php?mode=search&substring={quote_plus(brand)}"
    query = query or DEFAULT_BRAND
    return "search", f"{BASE}/search.php?mode=search&substring={quote_plus(query)}"


def discover_brand_url(brand: str) -> str | None:
    """Find the store's canonical brand/category URL from public navigation pages."""
    needles = {brand.lower(), brand.lower().replace("&", "and")}
    for url in (BASE + "/", BASE + "/manufacturers.php"):
        try:
            text = fetch_text(url, headers=HEADERS)
        except Exception:
            continue
        for href, label in re.findall(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', text, re.I | re.S):
            label_text = (clean_text(label) or "").lower()
            if label_text in needles:
                return absolute_url(href)
    return None


def paged_url(url: str, page: int, per_page: int) -> str:
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}page={page}&objects_per_page={per_page}"


def product_chunks(text: str) -> list[str]:
    chunks = re.findall(
        r'<li\b[^>]*class="[^"]*product-cell[^"]*"[^>]*>.*?</li>',
        text,
        re.I | re.S,
    )
    # Keep only catalogue cells, not carousel snippets.
    return [c for c in chunks if "product_block" in c and "custom-h2" in c]


def parse_listing_product(chunk: str) -> dict[str, Any] | None:
    link = re.search(r'<a\b[^>]*href=["\']([^"\']+\.html(?:\?[^"\']*)?)["\'][^>]*>\s*<div\b[^>]*class="custom-h2"[^>]*>(.*?)</div>', chunk, re.I | re.S)
    if not link:
        # In some themes the image link appears before the title link.
        href = re.search(r'<a\b[^>]*href=["\']([^"\']+\.html(?:\?[^"\']*)?)["\']', chunk, re.I | re.S)
        title = re.search(r'<div\b[^>]*class="custom-h2"[^>]*>(.*?)</div>', chunk, re.I | re.S)
        if not (href and title):
            return None
        url, name = href.group(1), title.group(1)
    else:
        url, name = link.group(1), link.group(2)
    img = re.search(r'<img\b[^>]*(?:data-src|src)=["\']([^"\']+)["\'][^>]*>', chunk, re.I | re.S)
    sku = re.search(r'data-sku=["\']([^"\']+)["\']', chunk, re.I)
    prices = [to_float(x) for x in re.findall(r'<span\b[^>]*class="currency"[^>]*>\s*\$?([^<]+)', chunk, re.I)]
    prices = [p for p in prices if p is not None]
    regular_price = prices[0] if prices else None
    auto_delivery_price = prices[1] if len(prices) > 1 else None
    product_url = absolute_url(url)
    return {
        "product_id": None,
        "sku": html.unescape(sku.group(1)) if sku else None,
        "name": clean_text(name),
        "url": product_url,
        "key": product_key(product_url),
        "image": absolute_url(img.group(1)) if img else None,
        "offers": [
            {
                "retailer": "Jumbo Pets",
                "currency": "AUD",
                "price": regular_price,
                "auto_delivery_price": auto_delivery_price,
                "availability": None,
                "url": product_url,
            }
        ],
    }


def parse_ld_products(text: str) -> list[dict[str, Any]]:
    products: list[dict[str, Any]] = []
    for body in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', text, re.I | re.S):
        raw = html.unescape(body).strip()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        nodes = data if isinstance(data, list) else [data]
        for node in nodes:
            if isinstance(node, dict) and node.get("@type") == "Product":
                products.append(node)
    return products


def parse_detail(product: dict[str, Any]) -> dict[str, Any]:
    url = product.get("url")
    if not url:
        return product
    text = fetch_text(url, headers=HEADERS)

    item_block = re.search(r'var\s+item\s*=\s*(\{.*?\});\s*klaviyo\.push', text, re.I | re.S)
    if item_block:
        block = item_block.group(1)
        for field, target in (("ProductID", "product_id"), ("SKU", "sku"), ("Brand", "brand")):
            match = re.search(rf'"{field}"\s*:\s*"([^"]*)"', block)
            if match:
                product[target] = html.unescape(match.group(1))
        cats = re.search(r'"Categories"\s*:\s*\[(.*?)\]', block, re.S)
        if cats:
            product["categories"] = [html.unescape(c) for c in re.findall(r"['\"]([^'\"]+)['\"]", cats.group(1))]

    ld_products = parse_ld_products(text)
    if ld_products:
        ld = ld_products[0]
        product["name"] = ld.get("name") or product.get("name")
        product["description"] = clean_text(ld.get("description"))
        brand = ld.get("brand")
        if isinstance(brand, dict):
            product["brand"] = brand.get("name") or product.get("brand")
        product["sku"] = ld.get("sku") or product.get("sku")
        gtin = first_valid_gtin(ld.get("gtin14"), ld.get("gtin13"), ld.get("gtin12"), ld.get("gtin8"), ld.get("gtin"))
        if gtin:
            product["gtin"] = gtin
        product["image"] = absolute_url(ld.get("image")) or product.get("image")
        offers = ld.get("offers") or []
        if isinstance(offers, dict):
            offers = [offers]
        parsed_offers = []
        for offer in offers:
            if not isinstance(offer, dict):
                continue
            parsed_offers.append(
                {
                    "retailer": "Jumbo Pets",
                    "currency": offer.get("priceCurrency") or "AUD",
                    "price": to_float(str(offer.get("price"))) if offer.get("price") is not None else None,
                    "auto_delivery_price": product.get("offers", [{}])[0].get("auto_delivery_price"),
                    "availability": str(offer.get("availability", "")).rsplit("/", 1)[-1] or None,
                    "price_valid_until": offer.get("priceValidUntil"),
                    "condition": str(offer.get("itemCondition", "")).rsplit("/", 1)[-1] or None,
                    "url": absolute_url(offer.get("url")) or product.get("url"),
                }
            )
        if parsed_offers:
            product["offers"] = parsed_offers

    # Variant JS contains size option labels keyed by variant id. This is read-only page data.
    option_names: dict[str, str] = {}
    for option_id, label in re.findall(r"names\[\d+\]\['options'\]\[(\d+)\]\s*=\s*\"([^\"]+)\"", text):
        option_names[option_id] = html.unescape(label)
    variants = []
    for variant_id, fields, option_id in re.findall(
        r"variants\[(\d+)\]\s*=\s*\[\[(.*?)\],\{\},\{\},\[\]\];.*?variants\[\1\]\[1\]\[\d+\]\s*=\s*(\d+);",
        text,
        re.I | re.S,
    ):
        parts = [p.strip().strip("'\"") for p in fields.split(",")]
        variants.append(
            {
                "variant_id": variant_id,
                "sku": parts[5] if len(parts) > 5 else product.get("sku"),
                "size": option_names.get(option_id),
                "price": to_float(parts[0] if parts else None),
                "rrp": to_float(parts[6] if len(parts) > 6 else None),
                "auto_delivery_price": to_float(parts[11] if len(parts) > 11 else None),
                "weight": to_float(parts[3] if len(parts) > 3 else None),
                "disabled": parts[10] == "1" if len(parts) > 10 else None,
                "url": f"{url}?vid={variant_id}",
            }
        )
    if variants:
        product["variants"] = variants
        variants_by_id = {v["variant_id"]: v for v in variants}
        for offer in product.get("offers") or []:
            match = re.search(r"[?&]vid=(\d+)", offer.get("url") or "")
            variant = variants_by_id.get(match.group(1)) if match else None
            if variant:
                offer["sku"] = variant.get("sku")
                offer["size"] = variant.get("size")
                offer["auto_delivery_price"] = variant.get("auto_delivery_price")
    return product


def extract(source_url: str, *, limit: int | None, per_page: int, sleep: float, details: bool) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    products: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    seen: set[str] = set()
    page = 1
    while limit is None or len(products) < limit:
        url = paged_url(source_url, page, per_page)
        text = fetch_text(url, headers=HEADERS)
        chunks = product_chunks(text)
        if not chunks:
            break
        added_this_page = 0
        for chunk in chunks:
            product = parse_listing_product(chunk)
            if not product or not product.get("url") or product["url"] in seen:
                continue
            seen.add(product["url"])
            if details:
                try:
                    product = parse_detail(product)
                except Exception as exc:
                    errors.append({"url": product.get("url") or "", "error": str(exc)})
            products.append(product)
            added_this_page += 1
            if limit is not None and len(products) >= limit:
                break
            polite_sleep(sleep)
        if added_this_page == 0:
            break
        page += 1
        polite_sleep(sleep)
    return products, errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract Jumbo Pets catalogue/search products to structured JSON")
    parser.add_argument("--brand", help=f"Brand/category to extract (default: {DEFAULT_BRAND!r})")
    parser.add_argument("--query", help="Search query; overrides default brand search when --brand is not supplied")
    parser.add_argument("--limit", type=int, help="Limit product groups for smoke tests")
    parser.add_argument("--output", required=True, help="Output JSON path")
    parser.add_argument("--per-page", type=int, default=12, help="Catalogue rows per page to request")
    parser.add_argument("--sleep", type=float, default=0.15, help="Delay between read-only HTTP requests")
    parser.add_argument("--no-details", action="store_true", help="Only parse listing pages; skip product detail pages")
    args = parser.parse_args()

    brand = args.brand if args.brand is not None else (None if args.query else DEFAULT_BRAND)
    mode, source_url = source_url_for(args.query, brand)
    products, errors = extract(source_url, limit=args.limit, per_page=args.per_page, sleep=args.sleep, details=not args.no_details)

    output = {
        "source": "jumbopets",
        "generated_at": now_iso(),
        "mode": mode,
        "brand": brand,
        "query": args.query,
        "source_url": source_url,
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
