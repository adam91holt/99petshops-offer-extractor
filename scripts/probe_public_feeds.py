#!/usr/bin/env python3
from __future__ import annotations

import argparse
import gzip
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any

from common import USER_AGENT, now_iso, polite_sleep

TARGETS = {
    "petbarn": "https://www.petbarn.com.au",
    "petcircle": "https://www.petcircle.com.au",
    "petstock": "https://www.petstock.com.au",
    "petpost": "https://www.petpost.com.au",
    "jumbopets": "https://www.jumbopets.com.au",
    "99petshops": "https://99petshops.com.au",
}

CANDIDATE_PATHS = [
    "/robots.txt",
    "/sitemap.xml",
    "/sitemap_index.xml",
    "/sitemap-products.xml",
    "/product-sitemap.xml",
    "/products-sitemap.xml",
    "/sitemap_products_1.xml",
    "/feed.xml",
    "/feeds/products.xml",
    "/feeds/google.xml",
    "/google.xml",
    "/google-shopping.xml",
    "/google_shopping.xml",
    "/googlebase.xml",
    "/google_product_feed.xml",
    "/google_merchant.xml",
    "/merchant-feed.xml",
    "/product_feed.xml",
    "/product-feed.xml",
    "/products.xml",
    "/products.csv",
    "/products.txt",
    "/facebook.xml",
    "/facebook-feed.xml",
    "/meta.xml",
    "/meta-feed.xml",
    "/catalog_feed.xml",
    "/catalog/products.csv",
    "/products.json?limit=5",
    "/collections/all/products.json?limit=5",
    "/api/catalog/products?limit=5",
]

INTERESTING_RE = re.compile(
    r"(feed|merchant|google|shopping|facebook|meta|klaviyo|catalog|product|sitemap|barcode|gtin|ean|upc|mpn|sku)",
    re.I,
)
FIELD_RE = re.compile(r"\b(gtin\d*|barcode|barcodes|ean|upc|mpn|model|sku|product_id|id|item_group_id)\b", re.I)
URL_RE = re.compile(r"https?://[^\s'\"<>\\)]+", re.I)


def request(url: str, *, timeout: int = 18) -> tuple[int | None, dict[str, str], bytes, str | None]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml,application/json,text/csv,text/plain,*/*;q=0.8",
        "Accept-Encoding": "gzip",
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(600_000)
            if resp.headers.get("content-encoding") == "gzip":
                data = gzip.decompress(data)
            return resp.status, dict(resp.headers), data, None
    except urllib.error.HTTPError as exc:
        data = b""
        try:
            data = exc.read(80_000)
            if exc.headers.get("content-encoding") == "gzip":
                data = gzip.decompress(data)
        except Exception:
            pass
        return exc.code, dict(exc.headers), data, str(exc)
    except Exception as exc:  # noqa: BLE001 - probe records all network failures
        return None, {}, b"", str(exc)


def decode(data: bytes) -> str:
    return data.decode("utf-8", "replace")


def classify(url: str, headers: dict[str, str], text: str) -> str:
    ctype = headers.get("Content-Type", "").lower()
    low_url = url.lower()
    stripped = text.lstrip()[:200].lower()
    if "json" in ctype or stripped.startswith(("{", "[")):
        return "json"
    if "xml" in ctype or low_url.endswith(".xml") or stripped.startswith("<?xml") or "<urlset" in stripped or "<rss" in stripped:
        return "xml"
    if "csv" in ctype or low_url.endswith(".csv"):
        return "csv"
    if low_url.endswith(".txt") or "text/plain" in ctype:
        return "text"
    return "html"


def json_keys(obj: Any, counter: Counter[str], samples: dict[str, Any], depth: int = 0) -> None:
    if depth > 7:
        return
    if isinstance(obj, dict):
        for key, val in obj.items():
            counter[str(key)] += 1
            if FIELD_RE.search(str(key)) and str(key) not in samples:
                samples[str(key)] = val if not isinstance(val, (dict, list)) else type(val).__name__
            json_keys(val, counter, samples, depth + 1)
    elif isinstance(obj, list):
        for val in obj[:30]:
            json_keys(val, counter, samples, depth + 1)


def analyze_payload(url: str, headers: dict[str, str], data: bytes) -> dict[str, Any]:
    text = decode(data)
    kind = classify(url, headers, text)
    fields: dict[str, Any] = {}
    field_counts: Counter[str] = Counter()
    gtin_examples: list[str] = []
    discovered_urls: list[str] = []

    if kind == "json":
        try:
            obj = json.loads(text)
            json_keys(obj, field_counts, fields)
        except Exception:
            pass
    else:
        for match in FIELD_RE.finditer(text[:500_000]):
            field_counts[match.group(1).lower()] += 1
        for name, value in re.findall(
            r"(?:<g:|<|\b)(gtin\d*|barcode|ean|upc|mpn|sku|product_id|item_group_id)(?:>|\s*=\s*[\"'])([^<\"']{1,80})",
            text[:500_000],
            re.I,
        ):
            fields.setdefault(name.lower(), html.unescape(value).strip())
        discovered_urls = [html.unescape(u.rstrip(".,;")) for u in URL_RE.findall(text[:500_000]) if INTERESTING_RE.search(u)][:25]

    for gtin in re.findall(r"\b\d{8}\b|\b\d{12,14}\b", text[:500_000]):
        if gtin not in gtin_examples:
            gtin_examples.append(gtin)
        if len(gtin_examples) >= 10:
            break

    return {
        "type": kind,
        "bytes_sampled": len(data),
        "interesting_field_counts": {k: v for k, v in field_counts.most_common(25) if FIELD_RE.search(k)},
        "sample_fields": fields,
        "numeric_identifier_examples": gtin_examples,
        "discovered_urls": discovered_urls,
        "useful_identifier_surface": bool(fields or any(k.lower() in {"gtin", "gtin13", "barcode", "ean", "upc", "mpn"} for k in field_counts)),
    }


def extract_home_discoveries(base: str, home_text: str) -> list[str]:
    urls: list[str] = []
    for raw in URL_RE.findall(home_text[:800_000]):
        u = html.unescape(raw.rstrip(".,;"))
        if (base in u or "/_next/" in u) and INTERESTING_RE.search(u):
            urls.append(u)
    for src in re.findall(r"<(?:script|link)\b[^>]+(?:src|href)=[\"']([^\"']+)[\"']", home_text, re.I):
        full = urllib.parse.urljoin(base, html.unescape(src))
        if "/_next/" in full or INTERESTING_RE.search(full):
            urls.append(full)
    for m in re.findall(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', home_text, re.S):
        try:
            blob = html.unescape(m)
            for u in URL_RE.findall(blob):
                if INTERESTING_RE.search(u):
                    urls.append(u)
        except Exception:
            pass
    return list(dict.fromkeys(urls))[:40]


def probe_target(name: str, base: str, *, sleep: float) -> dict[str, Any]:
    base = base.rstrip("/")
    out: dict[str, Any] = {"name": name, "base_url": base, "probes": [], "discovered_candidates": []}

    candidate_urls = [base + path for path in CANDIDATE_PATHS]

    # Homepage can reveal Next.js data, feed URLs, Klaviyo/catalog scripts, and static chunks.
    status, headers, data, error = request(base + "/")
    out["homepage"] = {"status": status, "content_type": headers.get("Content-Type"), "error": error}
    if status and 200 <= status < 400:
        home_text = decode(data)
        home_urls = extract_home_discoveries(base, home_text)
        out["homepage"]["discovered_urls"] = home_urls[:25]
        candidate_urls.extend(home_urls[:15])
        manifest_urls = [u for u in home_urls if "_buildManifest" in u or "buildManifest" in u]
        # If build manifest wasn't linked by full URL, try common Next.js static manifest path from script chunks.
        build_ids = re.findall(r"/_next/static/([^/]+)/", home_text)
        for bid in list(dict.fromkeys(build_ids))[:2]:
            manifest_urls.append(base + f"/_next/static/{bid}/_buildManifest.js")
        for mu in list(dict.fromkeys(manifest_urls))[:3]:
            ms, mh, md, me = request(mu)
            probe = {"url": mu, "status": ms, "content_type": mh.get("Content-Type"), "error": me, "source": "next_manifest"}
            if ms and 200 <= ms < 400:
                probe.update(analyze_payload(mu, mh, md))
                more = [urllib.parse.urljoin(base, u) for u in URL_RE.findall(decode(md)) if INTERESTING_RE.search(u)]
                candidate_urls.extend(more[:10])
            out["probes"].append(probe)
            polite_sleep(sleep)

    # robots can declare sitemap indexes/feed-ish paths.
    robots_url = base + "/robots.txt"
    rs, rh, rd, rexc = request(robots_url)
    if rs and 200 <= rs < 400:
        robots_text = decode(rd)
        for sm in re.findall(r"(?im)^\s*Sitemap:\s*(\S+)", robots_text):
            candidate_urls.append(html.unescape(sm.strip()))
        for path in re.findall(r"(?im)^\s*(?:Allow|Disallow):\s*(\S+)", robots_text):
            if INTERESTING_RE.search(path):
                candidate_urls.append(urllib.parse.urljoin(base, path.strip()))

    for url in list(dict.fromkeys(candidate_urls))[:80]:
        status, headers, data, error = request(url)
        probe: dict[str, Any] = {
            "url": url,
            "status": status,
            "content_type": headers.get("Content-Type"),
            "error": error,
        }
        if status and 200 <= status < 400 and data:
            probe.update(analyze_payload(url, headers, data))
            # Expand sitemap/feed indexes a little.
            if probe.get("type") == "xml":
                text = decode(data)
                locs = [html.unescape(x.strip()) for x in re.findall(r"<loc>(.*?)</loc>", text, re.S)]
                interesting_locs = [u for u in locs if INTERESTING_RE.search(u)]
                probe["sample_locs"] = locs[:10]
                probe["interesting_locs"] = interesting_locs[:20]
                out["discovered_candidates"].extend(interesting_locs[:20])
        # keep only successes, auth/forbidden, and likely feed endpoint misses; omit noisy 404s unless interesting
        if (status and status != 404) or any(token in url.lower() for token in ("feed", "google", "facebook", "meta", "products.json", "sitemap", "robots")):
            out["probes"].append(probe)
        polite_sleep(sleep)
    out["discovered_candidates"] = list(dict.fromkeys(out["discovered_candidates"]))[:50]
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Probe public feed/export/catalog surfaces for product identifiers.")
    parser.add_argument("--target", action="append", choices=sorted(TARGETS), help="Target(s) to probe. Defaults to all.")
    parser.add_argument("--output", default="data/public_feed_probe.json")
    parser.add_argument("--sleep", type=float, default=0.15)
    args = parser.parse_args()

    selected = args.target or list(TARGETS)
    results = {
        "source": "public_feed_probe",
        "generated_at": now_iso(),
        "targets": [probe_target(name, TARGETS[name], sleep=args.sleep) for name in selected],
    }
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {path}")
    for target in results["targets"]:
        useful = [p for p in target["probes"] if p.get("useful_identifier_surface")]
        print(f"{target['name']}: {len(useful)} useful identifier-like surfaces / {len(target['probes'])} recorded probes")
        for p in useful[:5]:
            print(f"  - {p['status']} {p['url']} fields={list((p.get('sample_fields') or {}).keys())[:8]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
