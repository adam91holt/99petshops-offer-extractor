# Pet Price Monitor

Read-only price intelligence spike for Petbarn vs Australian pet retailers.

## What is here

- `app.py` — small stdlib web app/API: paste a 99PetShops product URL and get extracted offers, resolved merchant links, GTINs, merchant identifiers, and page metadata.
- `scripts/extract_petbarn.py` — pulls Petbarn product URLs from public sitemaps, queries Petbarn's public GraphQL mesh by `url_key`, and writes structured JSON.
- `scripts/extract_petcircle.py` — queries Pet Circle's public read-only web catalogue API for a search query or brand browse page and can enrich detail-page Schema.org GTINs via `--enrich-jsonld`.
- `scripts/extract_petstock.py` — queries Petstock's public Algolia catalogue index, validates exposed `Barcode` values as true GTINs, and can enrich PDP GraphQL details via `--enrich-details`.
- `scripts/extract_petpost.py` — queries PetPost's public Algolia catalogue index, and can enrich GTINs from Petstock's shared Petspiration SKU/objectID records via `--enrich-petstock-barcodes`.
- `scripts/extract_jumbopets.py` — scrapes Jumbo Pets public listing/detail pages into structured product/variant JSON.
- `scripts/extract_99petshops.py` — pulls matched product groups and offer rows from 99PetShops search pages for seed matching; detects Cloudflare Turnstile and fails loudly instead of writing empty data. Optional `--scrape-offer-gtins` resolves outbound merchant detail pages and records validated GTIN candidates.
- `scripts/build_match_seed.py` — Petbarn↔competitor candidate matcher; uses exact validated GTIN matches first, then normalized name/pack-size scoring, while carrying retailer-local IDs for traceability.
- `scripts/gtin_coverage.py` — coverage report for true validated GTIN/barcode values vs SKU-only rows.
- `scripts/probe_barcode_search.py` — probes which retailer search/catalog surfaces can resolve products from a GTIN/barcode.
- `scripts/lookup_gtin_links.py` — given a validated GTIN, scans extracted/enriched JSON files and returns every known product/offer link carrying that GTIN.
- `scripts/analyze_99petshops.py` — summarizes 99PetShops outbound enrichment by store/domain/GTIN/source/error so we can see which merchants are worth direct extractors.
- `scripts/probe_public_feeds.py` — probes public robots/sitemap/feed/export/manifest endpoints for identifier-bearing product feeds.
- `scripts/probe_product_image_barcodes.py` — optional image-barcode experiment using `zxing-cpp`; current Royal Canin retailer image sample decoded 0/74 actual barcodes, with filename tokens recorded as weak/corroborate-only candidates.
- `scripts/deep_sniff_gtins.py`, `scripts/request_inventory.py`, `scripts/deep_context_gtins.py` — browser-backed scoping helpers for PDP/review-widget/network GTIN hunts.
- `scripts/smoke.py` — end-to-end Royal Canin smoke run across Petbarn + competitors.
- `scripts/common.py` — shared HTTP/JSON helpers.
- `data/` — ignored runtime outputs.

## Run the app

```bash
python3 app.py
# open http://127.0.0.1:8787
```

API example:

```bash
curl -s http://127.0.0.1:8787/api/extract \
  -H 'content-type: application/json' \
  -d '{"url":"https://99petshops.com.au/p/1584/Royal-Canin-Cat-Indoor-Adult-4kg","max_offer_details":25}'
```

The app is stdlib-only. It does live read-only HTTP against 99PetShops and outbound merchant PDPs, so Cloudflare Turnstile can still block some `/goto` resolution; blocked links are returned with explicit statuses (`blocked_403`, `blocked_turnstile`, `detail_not_found`, `skipped_detail_budget`) and fallback merchant-search URLs where possible. Successful extractions are cached locally in `.cache/extracts/`, so repeat requests can still return the last known offer map if 99PetShops later blocks the live fetch.

## Quick start

```bash
python3 scripts/extract_petbarn.py --brand "Royal Canin" --limit 25 --enrich-jsonld --output data/petbarn_royal_canin_sample.json
python3 scripts/extract_petcircle.py --query "Royal Canin" --limit 5 --enrich-jsonld --output data/petcircle_royal_canin_sample.json
python3 scripts/extract_petstock.py --query "Royal Canin" --limit 5 --enrich-details --output data/petstock_royal_canin_sample.json
python3 scripts/extract_petpost.py --query "Royal Canin" --limit 5 --enrich-petstock-barcodes --output data/petpost_royal_canin_sample.json
python3 scripts/extract_jumbopets.py --query "Royal Canin" --limit 5 --output data/jumbopets_royal_canin_sample.json
python3 scripts/extract_99petshops.py --brand "Royal Canin" --pages 1 --limit-products 1 --scrape-offer-gtins --max-offer-details 10 --output data/99petshops_royal_canin_gtin_sample.json --sleep 0
python3 scripts/build_match_seed.py --petbarn data/petbarn_royal_canin_sample.json --competitor data/petcircle_royal_canin_sample.json --competitor data/petstock_royal_canin_sample.json --competitor data/petpost_royal_canin_sample.json --competitor data/jumbopets_royal_canin_sample.json --competitor data/99petshops_royal_canin_gtin_sample.json --output data/match_seed_sample.json
python3 scripts/gtin_coverage.py data/petbarn_royal_canin_sample.json data/petcircle_royal_canin_sample.json data/petstock_royal_canin_sample.json data/petpost_royal_canin_sample.json data/jumbopets_royal_canin_sample.json data/99petshops_royal_canin_gtin_sample.json --output data/gtin_coverage_sample.json
python3 scripts/probe_barcode_search.py 3182550732154 3182550706933 9003579010051 3182550702423 --output data/barcode_search_probe.json
python3 scripts/probe_public_feeds.py --output data/public_feed_probe_experiment.json

# Or run the verified sample pipeline:
python3 scripts/smoke.py
```

## Output shape

Petbarn JSON:

```json
{
  "source": "petbarn",
  "generated_at": "...",
  "count": 1,
  "products": [
    {
      "group_name": "Royal Canin Indoor Adult Cat Food",
      "url": "https://www.petbarn.com.au/p/royal-canin-feline-indoor-cat-food",
      "url_key": "royal-canin-feline-indoor-cat-food",
      "variants": [
        {"sku": "30295", "name": "... 4kg", "gtin": "...", "size": "4kg", "regular_price": 97.99, "member_price": 59.0}
      ]
    }
  ]
}
```

99PetShops JSON:

```json
{
  "source": "99petshops",
  "brand": "Royal Canin",
  "products": [
    {
      "product_master_id": "1592",
      "matched_name": "Royal Canin Kitten 2Kg",
      "offers": [{"store": "Vet Supply", "price": 41.92, "shipping": "free shipping", "goto_url": "..."}]
    }
  ]
}
```

Competitor JSON uses one product group per record with `offers`/`variants` carrying retailer-specific SKU, size, price, subscription/member price where available, stock flags, image, and product URL.

## GTIN/barcode scoping

Current live evidence:

- Petbarn: true GTINs available via GraphQL/JSON-LD enrichment.
- Pet Circle: true GTINs available from product detail JSON-LD; use `--enrich-jsonld`.
- 99PetShops: no direct GTINs, but `--scrape-offer-gtins` can resolve outbound merchant detail pages and capture validated GTIN candidates plus merchant-local IDs (`sku`, Shopify variant IDs, BigCommerce `mpn`/`upc`) where merchant pages expose them. Deep Royal Canin Kitten sample: 28 offers, 7 GTIN-bearing, 10 with merchant identifiers.
- Petstock: true GTINs are available for many selected variants from Algolia `product_prod` `Barcode` values; PDP GraphQL still exposes internal SKUs/Shopify IDs only.
- PetPost: public PetPost surfaces expose internal SKUs only, but many PetPost SKUs/objectIDs are shared with Petstock/Petspiration; `--enrich-petstock-barcodes` uses Petstock Algolia `getObject` by shared SKU to copy validated `Barcode` values where available.
- Jumbo Pets: page microdata mislabels internal alphanumeric SKUs as `gtin8`; extractor validates and suppresses these false GTINs.

Use `scripts/gtin_coverage.py` after any run to separate true barcode coverage from SKU-only rows.

## Barcode search / lookup routes

`python3 scripts/probe_barcode_search.py ...` tests whether known GTINs can be used as lookup keys.

Current probe result (`data/barcode_search_probe.json`):

- Petbarn: yes. Public GraphQL `products(search: GTIN)` returns matching products/variants for known barcodes, then the script verifies the returned variant barcode equals the GTIN.
- Petstock: not via free-text search (`query=GTIN` returns 0), but yes via public Algolia catalogue scan because `product_prod` exposes explicit `Barcode` values. Use brand/category scans and match validated `Barcode` locally. Exact `getObject` by SKU/objectID also works.
- Pet Circle: direct public search API `/v1_1/search/<GTIN>` returned no product rows in the probe; use detail-page JSON-LD enrichment from product/catalogue results instead.
- PetPost: direct Algolia free-text barcode searches returned 0 and PetPost itself has no barcode field; however PetPost and Petstock share many Petspiration SKU/objectIDs, so exact Petstock Algolia `getObject(<PetPost SKU>)` can enrich PetPost rows with Petstock `Barcode`.
- 99PetShops: browser form submission and direct parameter probes hit Cloudflare/Turnstile during this run, so no direct barcode-search support is proven. Keep using outbound merchant PDP GTIN extraction from 99PetShops offer links. Shopify outbound merchant PDPs also expose a reliable `/products/<handle>.js` JSON route with `variants[].barcode`; `--scrape-offer-gtins` tries it before HTML scanning.
- Jumbo Pets: direct search probes were blocked/403 in terminal and previous deep sniffing found no true public GTIN route.

## Competitor priority

Current scripts cover the practical top competitor set for an MVP:

1. Pet Circle — public catalogue API, 220 Royal Canin search results in smoke metadata.
2. Petstock — public Algolia catalogue index, 195 Royal Canin search results in smoke metadata.
3. PetPost — public Algolia catalogue index, 199 Royal Canin search results in smoke metadata.

Jumbo Pets is included as a fourth long-tail/specialist competitor because 99PetShops shows it in the live Royal Canin offer set.

## Guardrails

- Read-only HTTP only. No cart/checkout/account mutation.
- Respect rate limits: the scripts default to conservative sequential requests.
- For competitor sites, prefer public product/category APIs or static pages; use 99PetShops as a seed, not the sole source of truth.
