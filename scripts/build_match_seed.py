#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from common import now_iso

SIZE_RE = re.compile(r"(?i)(\d+(?:\.\d+)?)\s*(kg|g|l|ml)\b(?:\s*x\s*(\d+))?|(?:x\s*(\d+)\s*)?(\d+(?:\.\d+)?)\s*(kg|g|l|ml)\b")
GTIN_RE = re.compile(r"\b(?:\d{8}|\d{12}|\d{13}|\d{14})\b")
SKUISH_RE = re.compile(r"\b[A-Z]{2,}\d+[A-Z0-9]*\b|\b\d{5,}\b", re.I)
STOP_TERMS = {
    "royal", "canin", "adult", "food", "dry", "wet", "cat", "dog", "dogs", "cats",
    "online", "delivery", "shop", "all", "products", "product", "the", "and", "with", "for", "your",
}


def norm(s: str | None) -> str:
    if not s:
        return ""
    s = s.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9.]+", " ", s)
    return " ".join(s.split())


def size_tokens(s: str | None) -> list[str]:
    if not s:
        return []
    tokens = []
    for m in SIZE_RE.finditer(s):
        raw = m.group(0).lower().replace(" ", "")
        tokens.append(raw)
    return tokens


def product_terms(name: str | None) -> set[str]:
    words = set(norm(name).split())
    return {w for w in words if len(w) > 2 and w not in STOP_TERMS}


def canonical_size_tokens(*values: str | None) -> list[str]:
    out: set[str] = set()
    for value in values:
        if not value:
            continue
        text = value.lower().replace("×", "x")
        for qty1, unit1, count1, count2, qty2, unit2 in SIZE_RE.findall(text):
            count = int(count1 or count2 or 1)
            qty = float(qty1 or qty2)
            unit = (unit1 or unit2).lower()
            if unit == "kg":
                qty *= 1000
                unit = "g"
            elif unit == "l":
                qty *= 1000
                unit = "ml"
            qty_text = str(int(qty)) if qty.is_integer() else str(qty).rstrip("0").rstrip(".")
            out.add(f"{count}x{qty_text}{unit}" if count != 1 else f"{qty_text}{unit}")
    return sorted(out)


def slug_from_url(url: str | None) -> str:
    if not url:
        return ""
    parts = [p for p in urlparse(url).path.strip("/").split("/") if p and p not in {"p", "product", "products"}]
    return norm(parts[-1]) if parts else ""


def filename_tokens(url: str | None) -> list[str]:
    if not url:
        return []
    filename = Path(urlparse(url).path).name
    return sorted(product_terms(filename))


def classify(values: list[str]) -> dict[str, list[str]]:
    text = " ".join(norm(v) for v in values if v)
    tokens = set(text.split())
    return {
        "species": [x for x in ("dog", "cat") if x in tokens or (x + "s") in tokens],
        "life_stage": [x for x in ("puppy", "kitten", "junior", "adult", "senior") if x in tokens],
        "form": [x for x in ("dry", "wet", "loaf", "gravy", "pouch", "can", "cans") if x in tokens],
        "category": [x for x in ("veterinary", "vet", "breed", "mini", "medium", "maxi", "giant") if x in tokens],
    }


def valid_gtin(value: Any) -> str | None:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) not in {8, 12, 13, 14}:
        return None
    total = 0
    for idx, char in enumerate(reversed(digits[:-1]), start=1):
        total += int(char) * (3 if idx % 2 else 1)
    check = (10 - (total % 10)) % 10
    return digits if check == int(digits[-1]) else None


def collect_gtins(value: Any) -> list[str]:
    """Collect validated GTINs from explicit barcode-ish fields only.

    We do not scan arbitrary IDs because retailer SKUs/Shopify IDs can be
    GTIN-shaped and sometimes pass check digits by coincidence.
    """
    out: list[str] = []

    def add(candidate: Any) -> None:
        gtin = valid_gtin(candidate)
        if gtin and gtin not in out:
            out.append(gtin)

    def walk(obj: Any, key_hint: str = "") -> None:
        if isinstance(obj, dict):
            for key, child in obj.items():
                lowered = str(key).lower()
                if lowered in {"gtin", "gtins", "barcode", "barcodes", "ean", "upc", "mpn"}:
                    if isinstance(child, list):
                        for item in child:
                            add(item)
                    else:
                        add(child)
                elif isinstance(child, (dict, list)):
                    walk(child, lowered)
        elif isinstance(obj, list):
            for child in obj:
                walk(child, key_hint)

    walk(value)
    return out


def offer_ids(offers: list[dict[str, Any]]) -> dict[str, list[str]]:
    shopify_variant_ids: set[str] = set()
    review_skus: set[str] = set()
    image_sku_tokens: set[str] = set()
    skus: set[str] = set()
    for offer in offers:
        if not isinstance(offer, dict):
            continue
        if offer.get("sku"):
            skus.add(str(offer["sku"]))
        variant_id = offer.get("variant_id") or offer.get("shopify_variant_id")
        if variant_id:
            shopify_variant_ids.add(str(variant_id))
        for key in ("review_sku", "reviewSku", "variation_id"):
            if offer.get(key):
                review_skus.add(str(offer[key]))
        image_sku_tokens.update(SKUISH_RE.findall(str(offer.get("image") or "")))
    return {
        "skus": sorted(skus),
        "shopify_variant_ids": sorted(shopify_variant_ids),
        "review_skus": sorted(review_skus),
        "image_sku_tokens": sorted(image_sku_tokens),
    }


def petbarn_variants(data: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for group in data.get("products", []):
        for variant in group.get("variants", []):
            gtins = collect_gtins(variant)
            attrs = {**(group.get("attributes") or {}), **(variant.get("attributes") or {})}
            name = variant.get("name") or group.get("group_name")
            url = variant.get("url") or group.get("url")
            image = variant.get("image") or group.get("image")
            rows.append({
                "source": "petbarn",
                "group_name": group.get("group_name"),
                "group_sku": group.get("group_sku"),
                "sku": variant.get("sku"),
                "name": name,
                "brand": attrs.get("brand_filter"),
                "url": url,
                "slug": variant.get("url_key") or group.get("url_key") or slug_from_url(url),
                "image": image,
                "gtin": gtins[0] if gtins else variant.get("gtin"),
                "gtins": gtins,
                "size": variant.get("size") or attrs.get("size"),
                "size_tokens": size_tokens(name),
                "canonical_size_tokens": canonical_size_tokens(name, variant.get("size"), attrs.get("size")),
                "terms": sorted(product_terms(name)),
                "slug_terms": sorted(product_terms(variant.get("url_key") or group.get("url_key") or slug_from_url(url))),
                "image_tokens": filename_tokens(image),
                "classifiers": classify([str(name or ""), str(group.get("description") or ""), *(str(v) for v in attrs.values() if v)]),
                "regular_price": variant.get("regular_price"),
                "member_price": variant.get("member_price"),
            })
    return rows


def competitor_groups(data: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    source = data.get("source")
    for group in data.get("products", []):
        name = (
            group.get("matched_name")
            or group.get("group_name")
            or group.get("title")
            or group.get("name")
            or group.get("display_name")
        )
        offers = group.get("offers") or group.get("variants") or []
        prices = []
        for offer in offers:
            for key in ("price", "regular_price", "member_price"):
                if isinstance(offer, dict) and isinstance(offer.get(key), (int, float)):
                    prices.append(float(offer[key]))
        direct_price = group.get("lowest_price") or group.get("price") or group.get("regular_price")
        if isinstance(direct_price, (int, float)):
            prices.append(float(direct_price))
        gtins = collect_gtins(group)
        ids = offer_ids(offers)
        categories = [str(x) for x in (group.get("categories") or [])]
        tags = [str(x) for x in (group.get("tags") or [])]
        offer_sizes = [str(o.get("size")) for o in offers if isinstance(o, dict) and o.get("size")]
        offer_images = [str(o.get("image")) for o in offers if isinstance(o, dict) and o.get("image")]
        image = group.get("image")
        slug = group.get("handle") or group.get("key") or slug_from_url(group.get("url"))
        rows.append({
            "source": source,
            "product_master_id": group.get("product_master_id") or group.get("group_id") or group.get("object_id") or group.get("product_id"),
            "sku": group.get("sku"),
            "brand": group.get("brand") or group.get("vendor"),
            "matched_name": name,
            "url": group.get("url"),
            "slug": slug,
            "image": image,
            "gtins": gtins,
            "primary_gtin": gtins[0] if gtins else None,
            "retailer_skus": sorted(set(ids["skus"] + ([str(group.get("sku"))] if group.get("sku") else []))),
            "shopify_variant_ids": ids["shopify_variant_ids"],
            "review_skus": ids["review_skus"],
            "image_sku_tokens": sorted(set(ids["image_sku_tokens"] + SKUISH_RE.findall(str(image or "")))),
            "variant_ids": ids["shopify_variant_ids"],
            "size_tokens": size_tokens(" ".join([str(name or ""), str(group.get("size") or ""), *offer_sizes])),
            "canonical_size_tokens": canonical_size_tokens(str(name or ""), str(group.get("size") or ""), *offer_sizes),
            "terms": sorted(product_terms(" ".join([str(name or ""), " ".join(categories)]))),
            "slug_terms": sorted(product_terms(slug)),
            "image_tokens": sorted(set(filename_tokens(image) + [tok for img in offer_images for tok in filename_tokens(img)])),
            "classifiers": classify([str(name or ""), str(group.get("description") or ""), " ".join(categories), " ".join(tags), str(group.get("product_category") or "")]),
            "lowest_price": min(prices) if prices else None,
            "offer_count": len(offers),
            "offers": offers,
        })
    return rows


def overlap(a: list[str] | set[str], b: list[str] | set[str]) -> set[str]:
    return set(a or []) & set(b or [])


def score(pb: dict[str, Any], comp: dict[str, Any]) -> tuple[float, list[str]]:
    reasons: list[str] = []
    pb_gtins = set(pb.get("gtins") or ([pb.get("gtin")] if pb.get("gtin") else []))
    comp_gtins = set(comp.get("gtins") or ([comp.get("primary_gtin")] if comp.get("primary_gtin") else []))
    if pb_gtins and comp_gtins and pb_gtins & comp_gtins:
        reasons.append("exact_gtin:" + ",".join(sorted(pb_gtins & comp_gtins)))
        return 1.0, reasons

    pb_terms = set(pb.get("terms") or [])
    comp_terms = set(comp.get("terms") or [])
    term_score = len(pb_terms & comp_terms) / len(pb_terms | comp_terms) if pb_terms and comp_terms else 0.0
    if pb_terms & comp_terms:
        reasons.append("title_terms:" + ",".join(sorted(pb_terms & comp_terms)))

    size_hit = overlap(pb.get("canonical_size_tokens") or pb.get("size_tokens") or [], comp.get("canonical_size_tokens") or comp.get("size_tokens") or [])
    size_score = 1.0 if size_hit else 0.0
    if size_hit:
        reasons.append("pack_size:" + ",".join(sorted(size_hit)))

    slug_terms = overlap(pb.get("slug_terms") or [], comp.get("slug_terms") or [])
    slug_score = len(slug_terms) / max(len(set(pb.get("slug_terms") or []) | set(comp.get("slug_terms") or [])), 1)
    if slug_terms:
        reasons.append("slug_terms:" + ",".join(sorted(slug_terms)))

    image_terms = overlap(pb.get("image_tokens") or [], comp.get("image_tokens") or [])
    image_score = len(image_terms) / max(len(set(pb.get("image_tokens") or []) | set(comp.get("image_tokens") or [])), 1)
    if image_terms:
        reasons.append("image_terms:" + ",".join(sorted(image_terms)))

    classifier_hits: list[str] = []
    for key in ("species", "life_stage", "form", "category"):
        hit = overlap((pb.get("classifiers") or {}).get(key, []), (comp.get("classifiers") or {}).get(key, []))
        classifier_hits.extend(f"{key}:{x}" for x in sorted(hit))
    classifier_score = min(len(classifier_hits) / 4, 1.0)
    if classifier_hits:
        reasons.append("classifiers:" + ",".join(classifier_hits))

    price = pb.get("member_price") or pb.get("regular_price")
    comp_price = comp.get("lowest_price")
    price_score = 0.0
    if isinstance(price, (int, float)) and isinstance(comp_price, (int, float)) and price and comp_price:
        ratio = max(float(price), float(comp_price)) / min(float(price), float(comp_price))
        if ratio <= 1.5:
            price_score = 1.0
            reasons.append("price_sanity")
        elif ratio <= 2.0:
            price_score = 0.5
            reasons.append("price_loose")

    sku_hit = bool(pb.get("sku") and pb.get("sku") in set(comp.get("retailer_skus") or []))
    sku_score = 1.0 if sku_hit else 0.0
    if sku_hit:
        reasons.append("same_retailer_sku_value")

    total = (
        term_score * 0.38
        + size_score * 0.22
        + slug_score * 0.14
        + image_score * 0.08
        + classifier_score * 0.10
        + price_score * 0.05
        + sku_score * 0.03
    )
    # Non-GTIN matches without pack-size agreement are useful as low-confidence
    # review leads only; cap them below the default threshold for seed output.
    if not size_hit:
        total = min(total, 0.49)
    # If both sides expose GTINs and none agree, demote the name/size match to a
    # manual-review hint. This prevents known-different variants/products from
    # seeding as confident matches while still allowing SKU-only retailers.
    if pb_gtins and comp_gtins and not (pb_gtins & comp_gtins):
        total = min(total, 0.34)
    return round(total, 4), reasons


def main() -> int:
    ap = argparse.ArgumentParser(description="Build rough Petbarn↔competitor match seed JSON")
    ap.add_argument("--petbarn", required=True)
    ap.add_argument("--competitor", required=True, action="append")
    ap.add_argument("--output", required=True)
    ap.add_argument("--min-score", type=float, default=0.35)
    ap.add_argument("--top", type=int, default=5)
    args = ap.parse_args()

    petbarn = petbarn_variants(json.loads(Path(args.petbarn).read_text()))
    competitors = []
    for path in args.competitor:
        competitors.extend(competitor_groups(json.loads(Path(path).read_text())))

    matches = []
    for pb in petbarn:
        scored = []
        for comp in competitors:
            s, reasons = score(pb, comp)
            if s >= args.min_score:
                scored.append({"score": s, "reasons": reasons, "competitor": comp})
        scored.sort(key=lambda r: r["score"], reverse=True)
        matches.append({"petbarn": pb, "candidates": scored[: args.top]})

    out = {
        "source": "match_seed",
        "generated_at": now_iso(),
        "petbarn_count": len(petbarn),
        "competitor_group_count": len(competitors),
        "matches": matches,
    }
    p = Path(args.output)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"output": str(p), "petbarn": len(petbarn), "matches": len(matches)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
