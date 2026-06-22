#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

KEYWORD_RE = re.compile(r"barcode|gtin|gtin8|gtin12|gtin13|gtin14|ean|upc|mpn|bazaarvoice|reviews\.io|yotpo|okendo|judge\.me|powerreviews|loox|stamped|turnto|openbazaar", re.I)
GTINISH_RE = re.compile(r"\b\d{8}\b|\b\d{12}\b|\b\d{13}\b|\b\d{14}\b")


def valid_gtin(value: str) -> str | None:
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    if len(digits) not in {8, 12, 13, 14}:
        return None
    total = 0
    for idx, char in enumerate(reversed(digits[:-1]), start=1):
        total += int(char) * (3 if idx % 2 else 1)
    check = (10 - (total % 10)) % 10
    return digits if check == int(digits[-1]) else None


def short(text: str, n: int = 900) -> str:
    text = re.sub(r"\s+", " ", text)
    return text[:n]


def sniff(urls: list[str], *, wait_ms: int, output: Path) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    report: dict[str, Any] = {"pages": [], "totals": {"responses": 0, "keyword_hits": 0, "valid_gtins": []}}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36",
            viewport={"width": 1440, "height": 1200},
        )
        for url in urls:
            page = ctx.new_page()
            seen: list[dict[str, Any]] = []

            def on_response(resp):
                entry = {
                    "url": resp.url,
                    "status": resp.status,
                    "content_type": resp.headers.get("content-type"),
                    "keyword_hit": False,
                    "valid_gtins": [],
                    "gtinish_sample": [],
                    "preview": None,
                }
                ctype = entry["content_type"] or ""
                if any(x in ctype for x in ("json", "text", "html", "javascript")):
                    try:
                        body = resp.text(timeout=5000)
                    except Exception:
                        body = ""
                    gtins = []
                    for candidate in GTINISH_RE.findall(body):
                        gtin = valid_gtin(candidate)
                        if gtin and gtin not in gtins:
                            gtins.append(gtin)
                    entry["valid_gtins"] = gtins[:30]
                    entry["gtinish_sample"] = sorted(set(GTINISH_RE.findall(body)))[:30]
                    if KEYWORD_RE.search(body) or gtins:
                        entry["keyword_hit"] = True
                        entry["preview"] = short(body)
                seen.append(entry)

            page.on("response", on_response)
            started = time.time()
            error = None
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=70000)
                page.wait_for_timeout(wait_ms)
                # Scroll to trigger lazy widgets/reviews/recs.
                for _ in range(4):
                    page.mouse.wheel(0, 1000)
                    page.wait_for_timeout(600)
                try:
                    page.locator("text=/review|rating|reviews/i").first.click(timeout=2000)
                    page.wait_for_timeout(1500)
                except Exception:
                    pass
                html = page.content()
            except Exception as exc:
                error = str(exc)
                html = ""
            page_gtins = []
            for candidate in GTINISH_RE.findall(html):
                gtin = valid_gtin(candidate)
                if gtin and gtin not in page_gtins:
                    page_gtins.append(gtin)
            keyword_hits = [r for r in seen if r.get("keyword_hit")]
            provider_urls = [r["url"] for r in seen if KEYWORD_RE.search(r["url"])]
            page_report = {
                "url": url,
                "final_url": page.url,
                "error": error,
                "elapsed_sec": round(time.time() - started, 2),
                "response_count": len(seen),
                "keyword_hit_count": len(keyword_hits),
                "provider_urls": provider_urls[:80],
                "page_valid_gtins": page_gtins[:50],
                "responses_with_hits": keyword_hits[:80],
            }
            report["pages"].append(page_report)
            report["totals"]["responses"] += len(seen)
            report["totals"]["keyword_hits"] += len(keyword_hits)
            for gtin in page_gtins:
                if gtin not in report["totals"]["valid_gtins"]:
                    report["totals"]["valid_gtins"].append(gtin)
            for r in keyword_hits:
                for gtin in r.get("valid_gtins") or []:
                    if gtin not in report["totals"]["valid_gtins"]:
                        report["totals"]["valid_gtins"].append(gtin)
            page.close()
        browser.close()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Deep browser request sniffer for GTIN/review-widget discovery")
    parser.add_argument("urls", nargs="+")
    parser.add_argument("--wait-ms", type=int, default=7000)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    report = sniff(args.urls, wait_ms=args.wait_ms, output=Path(args.output))
    print(json.dumps({
        "output": args.output,
        "pages": len(report["pages"]),
        "responses": report["totals"]["responses"],
        "keyword_hits": report["totals"]["keyword_hits"],
        "valid_gtins": report["totals"]["valid_gtins"][:30],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
