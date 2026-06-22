#!/usr/bin/env python3
from __future__ import annotations

import argparse, json, re
from pathlib import Path

PROVIDERS = re.compile(r'bazaar|bv|reviews\.io|yotpo|okendo|judge|powerreviews|loox|stamped|turnto|openbazaar|review|rating', re.I)


def main():
    ap=argparse.ArgumentParser(); ap.add_argument('urls', nargs='+'); ap.add_argument('--output', required=True); ap.add_argument('--wait-ms', type=int, default=9000)
    args=ap.parse_args()
    from playwright.sync_api import sync_playwright
    out=[]
    with sync_playwright() as p:
      b=p.chromium.launch(headless=True)
      ctx=b.new_context(user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36', viewport={'width':1440,'height':1200})
      for url in args.urls:
        page=ctx.new_page(); reqs=[]; resps=[]
        def on_request(req):
            try:
                post_data = req.post_data
            except Exception:
                post_data = None
            reqs.append({'method':req.method,'url':req.url,'resource_type':req.resource_type,'post_data':post_data[:500] if post_data else None})
        page.on('request', on_request)
        page.on('response', lambda resp: resps.append({'url':resp.url,'status':resp.status,'content_type':resp.headers.get('content-type')}))
        err=None
        try:
          page.goto(url, wait_until='domcontentloaded', timeout=70000); page.wait_for_timeout(args.wait_ms)
          for _ in range(5): page.mouse.wheel(0,1200); page.wait_for_timeout(700)
          try: page.locator('text=/review|reviews|rating/i').first.click(timeout=2000); page.wait_for_timeout(2000)
          except Exception: pass
        except Exception as e: err=str(e)
        all_urls=sorted({x['url'] for x in reqs+resps})
        out.append({'url':url,'final_url':page.url,'error':err,'request_count':len(reqs),'response_count':len(resps),'provider_urls':[u for u in all_urls if PROVIDERS.search(u)],'interesting_urls':[u for u in all_urls if re.search(r'api|graphql|product|review|rating|search|algolia|cdn|json|recommend|widget|shopify|bazaar|bv',u,re.I)][:250]})
        page.close()
      b.close()
    Path(args.output).write_text(json.dumps({'pages':out},indent=2,ensure_ascii=False),encoding='utf-8')
    print(json.dumps({'output':args.output,'pages':len(out),'providers':sum(len(p['provider_urls']) for p in out)},indent=2))
if __name__=='__main__': main()
