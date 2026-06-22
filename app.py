#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
import traceback
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from extract_99petshops import (  # type: ignore[import-not-found]  # noqa: E402
    classify_detail_status,
    merchant_search_url,
    parse_product_url,
)

CACHE = ROOT / ".cache" / "extracts"
DATA = ROOT / "data"


def product_id_from_url(url: str) -> str | None:
    match = re.search(r"/p/(\d+)/", url)
    return match.group(1) if match else None


def cache_path_for(url: str) -> Path | None:
    product_id = product_id_from_url(url)
    return CACHE / f"{product_id}.json" if product_id else None


def save_cached_result(url: str, result: dict) -> None:
    path = cache_path_for(url)
    if not path:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")


def normalize_cached_result(result: dict) -> dict:
    product = result.get("product") or {}
    for offer in product.get("offers") or []:
        offer.setdefault("fallback_search_url", merchant_search_url(offer.get("store"), offer.get("retailer_title")))
        offer.setdefault("detail_status", classify_detail_status(offer))
    return result


def load_cached_result(url: str) -> dict | None:
    product_id = product_id_from_url(url)
    if not product_id:
        return None
    candidates = [CACHE / f"{product_id}.json"]
    candidates.extend(sorted(DATA.glob(f"99petshops_{product_id}*.json"), key=lambda p: p.stat().st_mtime, reverse=True))
    for path in candidates:
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        products = data.get("products")
        if "product" in data:
            result = data
        elif isinstance(products, list) and products:
            result = {"url": url, "metadata": {"cached_from": str(path)}, "product": products[0]}
        else:
            continue
        result = normalize_cached_result(json.loads(json.dumps(result)))
        result["cache"] = {"hit": True, "path": str(path), "reason": "live_fetch_blocked_or_failed"}
        return result
    return None

HTML = r"""
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>99PetShops Offer Extractor</title>
  <style>
    :root { color-scheme: dark; --bg:#080b12; --card:#111827; --muted:#9ca3af; --text:#f9fafb; --accent:#38bdf8; --good:#34d399; --bad:#fb7185; --line:#253044; }
    * { box-sizing: border-box; }
    body { margin:0; font-family: Inter, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif; background: radial-gradient(circle at top left,#10243a,#080b12 42%); color:var(--text); }
    main { max-width:1180px; margin:0 auto; padding:38px 18px 80px; }
    h1 { margin:0 0 8px; font-size: clamp(32px,5vw,62px); letter-spacing:-0.06em; }
    .lede { margin:0 0 28px; color:var(--muted); font-size:18px; max-width:820px; }
    .panel { background:rgba(17,24,39,.86); border:1px solid var(--line); border-radius:22px; box-shadow:0 24px 80px rgba(0,0,0,.35); padding:18px; }
    form { display:grid; grid-template-columns:1fr auto auto; gap:12px; align-items:end; }
    label { display:block; font-size:13px; color:var(--muted); margin-bottom:7px; }
    input, select { width:100%; background:#07111f; color:var(--text); border:1px solid #243244; border-radius:12px; padding:13px 14px; font-size:15px; outline:none; }
    input:focus, select:focus { border-color:var(--accent); box-shadow:0 0 0 3px rgba(56,189,248,.14); }
    button { border:0; border-radius:12px; padding:14px 18px; background:linear-gradient(135deg,#38bdf8,#34d399); color:#03111c; font-weight:800; cursor:pointer; min-width:130px; }
    button:disabled { opacity:.55; cursor:wait; }
    .hint { color:var(--muted); font-size:13px; margin-top:10px; }
    .status { margin-top:18px; color:var(--muted); }
    .summary { display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:12px; margin:22px 0; }
    .stat { background:#0b1320; border:1px solid var(--line); border-radius:16px; padding:14px; }
    .stat b { display:block; font-size:26px; letter-spacing:-.04em; }
    .stat span { color:var(--muted); font-size:12px; }
    .grid { display:grid; grid-template-columns: 1fr; gap:12px; }
    .offer { background:#0b1320; border:1px solid var(--line); border-radius:16px; padding:14px; display:grid; grid-template-columns:minmax(140px,1.2fr) minmax(90px,.5fr) minmax(0,2fr) minmax(210px,1.4fr); gap:12px; align-items:start; }
    .store { font-weight:800; font-size:16px; }
    .price { color:var(--good); font-weight:900; font-size:18px; }
    .muted { color:var(--muted); font-size:13px; }
    .chips { display:flex; flex-wrap:wrap; gap:6px; }
    .chip { font-size:12px; color:#dbeafe; background:#10243a; border:1px solid #1e3a5f; padding:4px 8px; border-radius:999px; }
    .chip.good { color:#d1fae5; background:#06251c; border-color:#146c4f; }
    .chip.warn { color:#ffe4e6; background:#33121a; border-color:#733043; }
    a { color:#7dd3fc; overflow-wrap:anywhere; }
    details { margin-top:8px; }
    pre { white-space:pre-wrap; overflow:auto; max-height:420px; background:#050912; border:1px solid var(--line); border-radius:14px; padding:14px; color:#d1d5db; }
    .error { color:#fecdd3; background:#3b101a; border:1px solid #8f2638; padding:14px; border-radius:14px; margin-top:18px; }
    @media (max-width: 900px) { form { grid-template-columns:1fr; } .summary { grid-template-columns:repeat(2,1fr); } .offer { grid-template-columns:1fr; } }
  </style>
</head>
<body>
  <main>
    <h1>99PetShops offer extractor</h1>
    <p class="lede">Paste any 99PetShops product URL. The app pulls the offer table, resolves merchant links where possible, then extracts GTINs, Shopify/BigCommerce IDs, prices, shipping, and metadata.</p>
    <section class="panel">
      <form id="form">
        <div>
          <label for="url">99PetShops product URL</label>
          <input id="url" name="url" value="https://99petshops.com.au/p/1584/Royal-Canin-Cat-Indoor-Adult-4kg" placeholder="https://99petshops.com.au/p/..." required />
        </div>
        <div>
          <label for="limit">Offer detail limit</label>
          <select id="limit"><option>10</option><option selected>25</option><option>50</option><option>100</option></select>
        </div>
        <button id="submit" type="submit">Extract</button>
      </form>
      <div class="hint">Read-only. Some /goto links can hit Cloudflare Turnstile; the response marks those as unresolved instead of hiding it.</div>
      <div id="status" class="status"></div>
      <div id="error"></div>
    </section>
    <section id="results"></section>
  </main>
<script>
const $ = (id) => document.getElementById(id);
function money(v) { return v == null ? '—' : '$' + Number(v).toFixed(2); }
function esc(s) { return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
function chips(values, cls='') { return (values||[]).map(v => `<span class="chip ${cls}">${esc(v)}</span>`).join(''); }
function render(data) {
  const p = data.product || {};
  const offers = p.offers || [];
  const meta = data.metadata || {};
  const gtinOffers = offers.filter(o => (o.gtins && o.gtins.length) || o.gtin).length;
  const idOffers = offers.filter(o => o.merchant_identifiers).length;
  const rows = offers.map(o => {
    const gtins = o.gtins || (o.gtin ? [o.gtin] : []);
    const ids = o.merchant_identifiers ? Object.entries(o.merchant_identifiers).map(([k,v]) => `<div><b>${esc(k)}</b>: ${esc(Array.isArray(v) ? v.join(', ') : v)}</div>`).join('') : '<span class="muted">none</span>';
    const err = o.detail_error || o.shopify_product_js_error;
    const status = o.detail_status || (err ? 'detail_error' : 'not_attempted');
    const fallback = o.fallback_search_url ? `<div><a href="${esc(o.fallback_search_url)}" target="_blank" rel="noreferrer">fallback merchant search</a></div>` : '';
    return `<article class="offer">
      <div><div class="store">${esc(o.store || 'Unknown store')}</div><div class="muted">${esc(o.shipping || '')}</div><span class="chip ${status.includes('blocked') || status.includes('not_found') ? 'warn' : ''}">${esc(status)}</span></div>
      <div><div class="price">${money(o.price)}</div><div class="muted">${esc(o.unit_price_text || '')}</div></div>
      <div><a href="${esc(o.resolved_url || o.goto_url || '#')}" target="_blank" rel="noreferrer">${esc(o.resolved_url || o.goto_url || 'No URL')}</a><div class="muted">${esc(o.retailer_title || '')}</div>${fallback}${err ? `<div class="chip warn">${esc(err)}</div>` : ''}</div>
      <div><div class="chips">${chips(gtins,'good')}${o.gtin_source ? `<span class="chip">${esc(o.gtin_source)}</span>` : ''}</div><details><summary class="muted">merchant identifiers</summary>${ids}</details></div>
    </article>`;
  }).join('');
  $('results').innerHTML = `<section class="summary">
    <div class="stat"><b>${esc(p.product_master_id || '—')}</b><span>product_master_id</span></div>
    <div class="stat"><b>${offers.length}</b><span>offers</span></div>
    <div class="stat"><b>${gtinOffers}</b><span>GTIN offers</span></div>
    <div class="stat"><b>${idOffers}</b><span>identifier offers</span></div>
    <div class="stat"><b>${money(p.lowest_price)}</b><span>lowest price</span></div>
  </section>
  <section class="panel">
    <h2>${esc(p.matched_name || meta.title || 'Extracted product')}</h2>
    <p class="muted">${esc(meta.description || '')}</p>
    <div class="chips">${chips(p.gtins || [], 'good')}</div>
    <details><summary>Page metadata JSON</summary><pre>${esc(JSON.stringify(meta, null, 2))}</pre></details>
  </section>
  <div class="grid" style="margin-top:16px">${rows}</div>
  <section class="panel" style="margin-top:16px"><details><summary>Raw JSON</summary><pre>${esc(JSON.stringify(data, null, 2))}</pre></details></section>`;
}
$('form').addEventListener('submit', async (e) => {
  e.preventDefault();
  $('error').innerHTML = '';
  $('results').innerHTML = '';
  $('status').textContent = 'Extracting and enriching offers…';
  $('submit').disabled = true;
  try {
    const resp = await fetch('/api/extract', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({url: $('url').value, max_offer_details: Number($('limit').value)})});
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || 'Request failed');
    const cacheNote = data.cache?.hit ? ` Served from cache because live fetch was blocked: ${data.live_error || ''}` : '';
    $('status').textContent = `Done: ${data.product?.offers?.length || 0} offers extracted.${cacheNote}`;
    render(data);
  } catch (err) {
    $('status').textContent = '';
    $('error').innerHTML = `<div class="error">${esc(err.message || err)}</div>`;
  } finally { $('submit').disabled = false; }
});
</script>
</body>
</html>
"""


def json_response(handler: BaseHTTPRequestHandler, status: int, payload: dict) -> None:
    body = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        print(f"{self.address_string()} - {format % args}")

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/" or parsed.path == "/index.html":
            body = HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/healthz":
            json_response(self, 200, {"ok": True})
            return
        json_response(self, 404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if urlparse(self.path).path != "/api/extract":
            json_response(self, 404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
            url = str(payload.get("url") or "").strip()
            if not url.startswith("https://99petshops.com.au/p/"):
                json_response(self, 400, {"error": "Paste a 99PetShops product URL like https://99petshops.com.au/p/..."})
                return
            max_offer_details = int(payload.get("max_offer_details") or 25)
            max_offer_details = max(0, min(max_offer_details, 100))
            try:
                result = parse_product_url(
                    url,
                    scrape_offer_gtins=True,
                    max_offer_details=max_offer_details,
                )
                result["cache"] = {"hit": False}
                save_cached_result(url, result)
                json_response(self, 200, result)
            except Exception as exc:
                cached = load_cached_result(url)
                if cached is not None:
                    cached["live_error"] = str(exc)
                    json_response(self, 200, cached)
                    return
                raise
        except Exception as exc:
            json_response(self, 500, {"error": str(exc), "traceback": traceback.format_exc(limit=5)})


def main() -> int:
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8787"))
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"99PetShops offer extractor running on http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
