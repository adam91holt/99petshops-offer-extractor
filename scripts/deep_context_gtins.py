#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

GTINISH_RE = re.compile(r"\b\d{8}\b|\b\d{12}\b|\b\d{13}\b|\b\d{14}\b")


def valid_gtin(value: str) -> str | None:
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    if len(digits) not in {8, 12, 13, 14}:
        return None
    total = 0
    for idx, char in enumerate(reversed(digits[:-1]), start=1):
        total += int(char) * (3 if idx % 2 else 1)
    return digits if (10 - (total % 10)) % 10 == int(digits[-1]) else None


def contexts(text: str, needle: str, width: int = 220) -> list[str]:
    out = []
    for m in re.finditer(re.escape(needle), text):
        out.append(re.sub(r"\s+", " ", text[max(0, m.start()-width):m.end()+width]))
    return out[:10]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("--output", required=True)
    parser.add_argument("--wait-ms", type=int, default=9000)
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b=p.chromium.launch(headless=True)
        page=b.new_page(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36", viewport={"width":1440,"height":1200})
        responses=[]
        def on_response(resp):
            ctype=resp.headers.get('content-type','')
            if not any(x in ctype for x in ['json','text','html','javascript']):
                return
            try: body=resp.text(timeout=4000)
            except Exception: return
            vals=sorted({valid_gtin(x) for x in GTINISH_RE.findall(body) if valid_gtin(x)})
            kw=bool(re.search(r'barcode|gtin|ean|upc|mpn|review|sku|bazaar|yotpo|okendo|powerreviews|loox|stamped|turnto', body, re.I))
            if vals or kw or re.search(r'reviews\.io|bazaar|yotpo|okendo|powerreviews|loox|stamped|turnto', resp.url, re.I):
                responses.append({
                    'url':resp.url,'status':resp.status,'content_type':ctype,'valid_gtins':vals[:30],
                    'keyword_contexts': [re.sub(r'\s+',' ', body[max(0,m.start()-120):m.end()+180]) for m in list(re.finditer(r'barcode|gtin|ean|upc|mpn|sku', body, re.I))[:8]],
                    'gtin_contexts': {v: contexts(body,v,180) for v in vals[:10]},
                    'preview': re.sub(r'\s+',' ',body[:1000])
                })
        page.on('response',on_response)
        page.goto(args.url,wait_until='domcontentloaded',timeout=70000)
        page.wait_for_timeout(args.wait_ms)
        for _ in range(5):
            page.mouse.wheel(0,1100); page.wait_for_timeout(600)
        html=page.content()
        vals=sorted({valid_gtin(x) for x in GTINISH_RE.findall(html) if valid_gtin(x)})
        out={'url':args.url,'final_url':page.url,'page_valid_gtins':vals,'page_gtin_contexts':{v:contexts(html,v,240) for v in vals},'responses':responses}
        Path(args.output).write_text(json.dumps(out,indent=2,ensure_ascii=False),encoding='utf-8')
        print(json.dumps({'output':args.output,'page_valid_gtins':vals,'responses':len(responses)},indent=2))
        b.close()
    return 0
if __name__=='__main__': raise SystemExit(main())
