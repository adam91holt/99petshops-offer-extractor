#!/usr/bin/env python3
from __future__ import annotations

import argparse
import html
import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote_plus, urljoin, urlparse, urlunparse

from common import fetch_text, now_iso, polite_sleep, resolve_redirect

BASE = "https://99petshops.com.au"

STORE_SEARCH_URLS = {
    "Pet Circle": "https://www.petcircle.com.au/search?q={q}",
    "Petbarn": "https://www.petbarn.com.au/search?text={q}",
    "PETstock": "https://www.petstock.com.au/search?query={q}",
    "PetPost": "https://www.petpost.com.au/search?q={q}",
    "Jumbo Pets": "https://www.jumbopets.com.au/search.php?search_query={q}",
    "Pet Chemist": "https://petchemist.com.au/search?q={q}",
    "Pet City": "https://www.petcity.com.au/search?q={q}",
    "eBay": "https://www.ebay.com.au/sch/i.html?_nkw={q}",
}


def merchant_search_url(store: str | None, title: str | None) -> str | None:
    if not store or not title:
        return None
    template = STORE_SEARCH_URLS.get(store)
    if not template:
        return None
    return template.format(q=quote_plus(title))


def classify_detail_status(offer: dict) -> str:
    if offer.get("gtin") or offer.get("gtins"):
        return "gtin_enriched"
    if offer.get("merchant_identifiers"):
        return "identifiers_only"
    err = offer.get("detail_error") or offer.get("shopify_product_js_error")
    if err:
        text = str(err).lower()
        if "403" in text or "forbidden" in text:
            return "blocked_403"
        if "404" in text or "not found" in text:
            return "detail_not_found"
        if "turnstile" in text or "challenge" in text:
            return "blocked_turnstile"
        return "detail_error"
    if offer.get("resolved_url"):
        return "resolved_no_identifiers"
    return "not_attempted"


def clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    value = re.sub(r"<[^>]+>", " ", value)
    return " ".join(html.unescape(value).split())


def to_float(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return float(value.replace("$", "").replace(",", ""))
    except ValueError:
        return None


def valid_gtin(value: str | None) -> str | None:
    """Return an 8/12/13/14-digit GTIN with a valid check digit, else None."""
    if not value:
        return None
    digits = re.sub(r"[\s-]", "", html.unescape(str(value)).strip())
    if not re.fullmatch(r"\d{8}|\d{12}|\d{13}|\d{14}", digits):
        return None
    total = 0
    for idx, char in enumerate(reversed(digits[:-1]), start=1):
        total += int(char) * (3 if idx % 2 else 1)
    check = (10 - (total % 10)) % 10
    return digits if check == int(digits[-1]) else None


def shopify_product_js_url(url: str) -> str | None:
    """Return Shopify's public /products/<handle>.js URL for a product page, if applicable."""
    parsed = urlparse(url)
    if "/products/" not in parsed.path:
        return None
    path = parsed.path.rstrip("/")
    if path.endswith(".js"):
        return urlunparse(parsed._replace(query="", fragment=""))
    if path.endswith(".json"):
        path = path.removesuffix(".json")
    return urlunparse(parsed._replace(path=f"{path}.js", query="", fragment=""))


def extract_identifiers_from_shopify_product_json(text: str) -> dict:
    """Extract Shopify public product .js identifiers without treating SKUs as global."""
    try:
        product = json.loads(text)
    except json.JSONDecodeError:
        return {"gtins": [], "shopify_product_id": None, "variant_ids": [], "skus": []}
    seen_gtins: set[str] = set()
    gtins: list[str] = []
    variant_ids: list[str] = []
    skus: list[str] = []
    for variant in product.get("variants") or []:
        gtin = valid_gtin(str(variant.get("barcode") or ""))
        if gtin and gtin not in seen_gtins:
            seen_gtins.add(gtin)
            gtins.append(gtin)
        if variant.get("id") is not None:
            variant_ids.append(str(variant["id"]))
        if variant.get("sku"):
            skus.append(str(variant["sku"]))
    return {
        "gtins": gtins,
        "shopify_product_id": str(product.get("id")) if product.get("id") is not None else None,
        "variant_ids": sorted(set(variant_ids)),
        "skus": sorted(set(skus)),
        "handle": product.get("handle"),
    }


def extract_gtins_from_shopify_product_json(text: str) -> list[str]:
    """Extract validated barcodes from Shopify's public product .js JSON endpoint."""
    return extract_identifiers_from_shopify_product_json(text)["gtins"]


def extract_identifiers_from_html(text: str) -> dict:
    identifiers: dict[str, list[str]] = {"gtins": [], "upcs": [], "mpns": [], "skus": []}
    for key, value in re.findall(r'"(sku|upc|mpn|gtin|gtin8|gtin12|gtin13|gtin14|ean|barcode)"\s*:\s*(?:"([^"<]*)"|null)', text, re.I):
        value = html.unescape(value or "").strip()
        if not value:
            continue
        lowered = key.lower()
        if lowered in {"gtin", "gtin8", "gtin12", "gtin13", "gtin14", "ean", "barcode", "upc"}:
            gtin = valid_gtin(value)
            if gtin and gtin not in identifiers["gtins"]:
                identifiers["gtins"].append(gtin)
            if lowered == "upc" and gtin and gtin not in identifiers["upcs"]:
                identifiers["upcs"].append(gtin)
        elif lowered == "mpn":
            identifiers["mpns"].append(value)
        elif lowered == "sku":
            identifiers["skus"].append(value)
    for key in identifiers:
        identifiers[key] = sorted(set(identifiers[key]))
    return identifiers


def extract_gtins_from_html(text: str) -> list[str]:
    candidates: list[str] = []
    # Merchant PDPs expose real barcodes in a few common public page-data forms:
    # - BigCommerce BCData: {"upc":"318...","gtin":null}
    # - Shopify product JSON: "barcode":"318..."
    # - Shopify/JSON-LD offers: "gtin13": 318... (numeric, not quoted)
    # - Some Shopify themes use JSON-LD "mpn" for the manufacturer barcode.
    # Keep this keyword-scoped and still validate check digits to avoid random page IDs.
    candidates.extend(
        match.group(1)
        for match in re.finditer(
            r'"(?:gtin|gtin8|gtin12|gtin13|gtin14|upc|ean|barcode|mpn)"\s*:\s*"([^"<]+)"',
            text,
            re.I,
        )
    )
    candidates.extend(
        match.group(1)
        for match in re.finditer(
            r'"(?:gtin|gtin8|gtin12|gtin13|gtin14|upc|ean|barcode|mpn)"\s*:\s*(\d[\d\s-]{6,18}\d)\b',
            text,
            re.I,
        )
    )
    candidates.extend(
        match.group(1)
        for match in re.finditer(
            r'<meta\b(?=[^>]+itemprop=["\'](?:gtin|gtin8|gtin12|gtin13|gtin14|upc|ean)["\'])(?=[^>]+content=["\']([^"\']+))[^>]*>',
            text,
            re.I,
        )
    )
    candidates.extend(
        match.group(1)
        for match in re.finditer(
            r'<meta\b(?=[^>]+content=["\']([^"\']+))(?=[^>]+itemprop=["\'](?:gtin|gtin8|gtin12|gtin13|gtin14|upc|ean)["\'])[^>]*>',
            text,
            re.I,
        )
    )
    candidates.extend(re.findall(r'data-product-upc[^>]*>\s*([\d\s-]{8,20})\s*<', text, re.I))
    seen: set[str] = set()
    gtins: list[str] = []
    for candidate in candidates:
        gtin = valid_gtin(candidate)
        if gtin and gtin not in seen:
            seen.add(gtin)
            gtins.append(gtin)
    return gtins


def resolve_redirect_chain(url: str, *, max_hops: int = 8, timeout: int = 20) -> str | None:
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
            return None

    opener = urllib.request.build_opener(NoRedirect)
    current = url
    for _ in range(max_hops):
        req = urllib.request.Request(current, headers={"User-Agent": "Mozilla/5.0 Chrome/126"})
        try:
            resp = opener.open(req, timeout=timeout)
            return resp.geturl() or current
        except urllib.error.HTTPError as exc:
            location = exc.headers.get("Location")
            if not location:
                return current
            current = urljoin(current, location)
    return current


def scrape_offer_detail(offer: dict) -> None:
    if not offer.get("goto_url"):
        return
    resolved_url = resolve_redirect_chain(offer["goto_url"])
    offer["resolved_url"] = resolved_url
    if not resolved_url or not resolved_url.startswith(("http://", "https://")):
        offer["detail_status"] = classify_detail_status(offer)
        return
    if resolved_url.startswith(BASE):
        offer["detail_error"] = "99PetShops goto did not resolve (likely Turnstile/challenge); retry with browser-backed capture or known merchant URL"
        offer["detail_status"] = classify_detail_status(offer)
        return
    shopify_js = shopify_product_js_url(resolved_url)
    if shopify_js:
        try:
            text = fetch_text(shopify_js, headers={"Accept": "application/json,text/javascript,*/*"})
            identifiers = extract_identifiers_from_shopify_product_json(text)
            gtins = identifiers.get("gtins") or []
            offer["merchant_identifiers"] = {k: v for k, v in identifiers.items() if v}
            if gtins:
                offer["gtin_source"] = "shopify_product_js"
                offer["shopify_product_js_url"] = shopify_js
                if len(gtins) == 1:
                    offer["gtin"] = gtins[0]
                offer["gtins"] = gtins
                offer["detail_status"] = classify_detail_status(offer)
                return
        except Exception as exc:
            offer["shopify_product_js_error"] = str(exc)
    try:
        text = fetch_text(resolved_url, headers={"Accept": "text/html,application/xhtml+xml"})
    except Exception as exc:
        offer["detail_error"] = str(exc)
        offer["detail_status"] = classify_detail_status(offer)
        return
    identifiers = extract_identifiers_from_html(text)
    if any(identifiers.values()):
        offer["merchant_identifiers"] = {k: v for k, v in identifiers.items() if v}
    gtins = identifiers.get("gtins") or extract_gtins_from_html(text)
    if gtins:
        offer["gtin_source"] = "html_keywords"
        if len(gtins) == 1:
            offer["gtin"] = gtins[0]
        offer["gtins"] = gtins
    offer["detail_status"] = classify_detail_status(offer)


def summarize_offers(offers: list[dict]) -> dict:
    all_gtins: set[str] = set()
    single_gtin_votes: dict[str, int] = {}
    merchant_identifier_coverage = 0
    resolved_offer_count = 0
    detail_error_count = 0
    sources: dict[str, int] = {}
    for offer in offers:
        if offer.get("resolved_url") and not str(offer.get("resolved_url")).startswith(BASE):
            resolved_offer_count += 1
        if offer.get("merchant_identifiers"):
            merchant_identifier_coverage += 1
        if offer.get("detail_error") or offer.get("shopify_product_js_error"):
            detail_error_count += 1
        if offer.get("gtin_source"):
            sources[offer["gtin_source"]] = sources.get(offer["gtin_source"], 0) + 1
        if offer.get("gtin"):
            gtin = offer["gtin"]
            all_gtins.add(gtin)
            single_gtin_votes[gtin] = single_gtin_votes.get(gtin, 0) + 1
        for gtin in offer.get("gtins") or []:
            if valid_gtin(str(gtin)):
                all_gtins.add(str(gtin))
    reliable_single = None
    if single_gtin_votes:
        # Product-level gtin is only a deterministic assignment when every
        # single-GTIN merchant agrees. Multi-variant merchant pages remain as
        # candidates, not a forced product barcode.
        reliable = sorted(single_gtin_votes)
        if len(reliable) == 1:
            reliable_single = reliable[0]
    return {
        "gtin": reliable_single,
        "gtins": sorted(all_gtins),
        "single_gtin_votes": single_gtin_votes,
        "gtin_source_counts": sources,
        "resolved_offer_count": resolved_offer_count,
        "merchant_identifier_coverage": merchant_identifier_coverage,
        "detail_error_count": detail_error_count,
        "gtin_offer_count": sum(bool(o.get("gtin") or o.get("gtins")) for o in offers),
    }


def parse_offer(anchor_html: str) -> dict:
    href = re.search(r'href="([^"]+)"', anchor_html)
    onclick = re.search(r"link_domain: '([^']+)'.*?link_url: '([^']+)'", anchor_html, re.S)
    sp_price = re.search(r'<span class="sp-price">\s*\$?([^<\s]+)', anchor_html)
    highlighted = re.search(r'Lowest Price\s*<span>\$?([^<]+)</span>', anchor_html, re.S)
    shipping = re.search(r'<(?:p|span) class="shipping">\s*([^<]+)', anchor_html)
    unit_price = re.search(r'<p class="unit-price">\s*([^<]+)', anchor_html)
    goto_url = urljoin(BASE, html.unescape(href.group(1))) if href else None
    store = html.unescape(onclick.group(1)) if onclick else None
    title = html.unescape(onclick.group(2)) if onclick else None
    return {
        "store": store,
        "retailer_title": title,
        "price": to_float((sp_price or highlighted).group(1) if (sp_price or highlighted) else None),
        "shipping": clean_text(shipping.group(1)) if shipping else None,
        "unit_price_text": clean_text(unit_price.group(1)) if unit_price else None,
        "goto_url": goto_url,
        "fallback_search_url": merchant_search_url(store, title),
        "detail_status": "not_attempted",
    }


def parse_product_chunk(
    chunk: str,
    *,
    resolve: bool = False,
    scrape_offer_gtins: bool = False,
    detail_budget: list[int] | None = None,
) -> dict:
    pid = re.search(r'<input id="productMasterId"[^>]+value="(\d+)"', chunk)
    h2 = re.search(r"<h2>\s*(.*?)\s*</h2>", chunk, re.S)
    alert = re.search(r'data-product-master-name="([^"]+)"', chunk)
    max_price = re.search(r'data-max-price="([^"]+)"', chunk)
    count = re.search(r'data-count="(\d+)"[^>]*class="link-prices"', chunk)
    anchors = re.findall(r'<a href="/goto/\d+".*?</a>', chunk, re.S)
    offers_by_key = {}
    for a in anchors:
        offer = parse_offer(a)
        key = (offer.get("goto_url"), offer.get("store"))
        existing = offers_by_key.get(key)
        # The first product link often appears once around the image and once around details.
        # Keep the richer row with price/shipping/unit-price fields populated.
        richness = sum(1 for field in ("price", "shipping", "unit_price_text") if offer.get(field) is not None)
        existing_richness = sum(1 for field in ("price", "shipping", "unit_price_text") if existing and existing.get(field) is not None)
        if existing is None or richness >= existing_richness:
            offers_by_key[key] = offer
    offers = []
    for offer in offers_by_key.values():
        if scrape_offer_gtins and offer.get("goto_url") and (detail_budget is None or detail_budget[0] > 0):
            scrape_offer_detail(offer)
            if detail_budget is not None:
                detail_budget[0] -= 1
            polite_sleep(0.05)
        elif resolve and offer.get("goto_url"):
            offer["resolved_url"] = resolve_redirect_chain(offer["goto_url"]) or resolve_redirect(offer["goto_url"])
            offer["detail_status"] = classify_detail_status(offer)
            polite_sleep(0.05)
        elif scrape_offer_gtins and detail_budget is not None and detail_budget[0] <= 0:
            offer["detail_status"] = "skipped_detail_budget"
        else:
            offer["detail_status"] = classify_detail_status(offer)
        offers.append(offer)
    summary = summarize_offers(offers)
    return {
        "product_master_id": pid.group(1) if pid else None,
        "matched_name": (clean_text(h2.group(1) if h2 else None) or (html.unescape(alert.group(1)) if alert else None)),
        "gtin": summary["gtin"],
        "gtins": summary["gtins"],
        "single_gtin_votes": summary["single_gtin_votes"],
        "gtin_source_counts": summary["gtin_source_counts"],
        "resolved_offer_count": summary["resolved_offer_count"],
        "merchant_identifier_coverage": summary["merchant_identifier_coverage"],
        "detail_error_count": summary["detail_error_count"],
        "gtin_offer_count": summary["gtin_offer_count"],
        "lowest_price": to_float(max_price.group(1) if max_price else None),
        "other_price_count": int(count.group(1)) if count else None,
        "offers": offers,
    }


def product_chunks_from_html(text: str) -> list[str]:
    if "cf-turnstile" in text or "Cloudflare security challenge" in text:
        raise RuntimeError("99PetShops returned a Cloudflare Turnstile challenge; retry later or use browser-backed capture")
    return re.findall(
        r'<li>\s*\r?\n\s*<input id="productMasterId".*?(?=\r?\n\s*</li>)', text, re.S
    )


def parse_product_url(
    url: str,
    *,
    resolve: bool = False,
    scrape_offer_gtins: bool = False,
    max_offer_details: int | None = None,
) -> dict:
    text = fetch_text(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html,*/*"})
    chunks = product_chunks_from_html(text)
    target_id = None
    match = re.search(r"/p/(\d+)/", url)
    if match:
        target_id = match.group(1)
    selected = None
    for chunk in chunks:
        if target_id and re.search(rf'<input id="productMasterId"[^>]+value="{re.escape(target_id)}"', chunk):
            selected = chunk
            break
    if selected is None and chunks:
        selected = chunks[0]
    if selected is None:
        raise RuntimeError("No 99PetShops product block found on page")
    product = parse_product_chunk(
        selected,
        resolve=resolve,
        scrape_offer_gtins=scrape_offer_gtins,
        detail_budget=[max_offer_details] if max_offer_details is not None else None,
    )
    metadata = extract_page_metadata(text)
    return {"url": url, "metadata": metadata, "product": product}


def extract_page_metadata(text: str) -> dict:
    def meta(name: str) -> str | None:
        patterns = [
            rf'<meta\b[^>]+name=["\']{re.escape(name)}["\'][^>]+content=["\']([^"\']*)',
            rf'<meta\b[^>]+property=["\']{re.escape(name)}["\'][^>]+content=["\']([^"\']*)',
        ]
        for pattern in patterns:
            m = re.search(pattern, text, re.I)
            if m:
                return html.unescape(m.group(1))
        return None
    title = re.search(r"<title>(.*?)</title>", text, re.S | re.I)
    jsonld = []
    for block in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', text, re.S | re.I):
        try:
            jsonld.append(json.loads(block.strip()))
        except Exception:
            pass
    return {
        "title": clean_text(title.group(1)) if title else None,
        "description": meta("description"),
        "og_title": meta("og:title"),
        "og_description": meta("og:description"),
        "jsonld": jsonld,
    }


def parse_page(
    brand: str,
    page: int,
    *,
    resolve: bool = False,
    scrape_offer_gtins: bool = False,
    detail_budget: list[int] | None = None,
) -> list[dict]:
    page_part = "" if page == 1 else f"&page={page}"
    url = f"{BASE}/Search?brandName={quote_plus(brand)}{page_part}"
    text = fetch_text(url)
    chunks = product_chunks_from_html(text)
    return [
        parse_product_chunk(
            chunk,
            resolve=resolve,
            scrape_offer_gtins=scrape_offer_gtins,
            detail_budget=detail_budget,
        )
        for chunk in chunks
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract 99PetShops matched product price rows")
    parser.add_argument("--brand", required=True)
    parser.add_argument("--pages", type=int, default=1)
    parser.add_argument("--limit-products", type=int, help="Limit product groups after parsing each page (for smoke tests)")
    parser.add_argument("--resolve-redirects", action="store_true")
    parser.add_argument("--scrape-offer-gtins", action="store_true", help="Visit resolved public offer detail pages and extract validated GTIN/UPC/EAN values")
    parser.add_argument("--max-offer-details", type=int, help="Cap offer detail pages visited when --scrape-offer-gtins is enabled")
    parser.add_argument("--output", required=True)
    parser.add_argument("--sleep", type=float, default=0.2)
    args = parser.parse_args()

    products = []
    errors = []
    detail_budget = [args.max_offer_details] if args.max_offer_details is not None else None
    for page in range(1, args.pages + 1):
        try:
            page_products = parse_page(
                args.brand,
                page,
                resolve=args.resolve_redirects,
                scrape_offer_gtins=args.scrape_offer_gtins,
                detail_budget=detail_budget,
            )
            products.extend(page_products)
            if args.limit_products is not None and len(products) >= args.limit_products:
                products = products[: args.limit_products]
                break
        except Exception as exc:
            errors.append({"page": page, "error": str(exc)})
            break
        polite_sleep(args.sleep)

    if errors and not products:
        print(json.dumps({"error": errors[0]["error"], "page": errors[0]["page"]}, indent=2))
        return 2

    output = {
        "source": "99petshops",
        "brand": args.brand,
        "generated_at": now_iso(),
        "pages": args.pages,
        "count": len(products),
        "error_count": len(errors),
        "errors": errors,
        "products": products,
    }
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"output": str(path), "count": len(products)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
