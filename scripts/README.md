# Scripts

## Petbarn

```bash
python3 scripts/extract_petbarn.py --brand "Royal Canin" --limit 25 --enrich-jsonld --output data/petbarn_royal_canin_sample.json
```

Key source surfaces:

- Sitemap index: `https://www.petbarn.com.au/media/sitemap/au/sitemap.xml`
- GraphQL endpoint: `https://mesh.petbarn.com.au/api/graphql`
- Product JSON-LD enrichment via `--enrich-jsonld` for GTIN/availability fallback.

## Pet Circle

```bash
python3 scripts/extract_petcircle.py --query "Royal Canin" --limit 25 --enrich-jsonld --output data/petcircle_royal_canin_sample.json
```

Key source surfaces:

- Public web catalogue API: `https://web.api.petcircle.com.au/v1_1/...`
- Product detail JSON-LD via Playwright enrichment for true GTINs.

## Petstock

```bash
python3 scripts/extract_petstock.py --query "Royal Canin" --limit 25 --enrich-details --output data/petstock_royal_canin_sample.json
```

Key source surfaces:

- Public Algolia search endpoint: `https://SAZG66NOPD-dsn.algolia.net/1/indexes/*/queries`
- Public PDP GraphQL endpoint: `https://services.petspiration-group.io/api/products/graphql` with `x-site-id: 1003`
- Algolia `product_prod` exposes a top-level `Barcode` for the selected variant on many hits; extractor validates GTIN check digits and maps it to the matching SKU/offer.
- PDP GraphQL enrichment exposes Shopify product/variant IDs, stock, dimensions, ingredients and specifications, but no GTIN/EAN/UPC/barcode fields.

## PetPost

```bash
python3 scripts/extract_petpost.py --query "Royal Canin" --limit 25 --enrich-petstock-barcodes --output data/petpost_royal_canin_sample.json
# or use the public vendor facet:
python3 scripts/extract_petpost.py --brand "Royal Canin" --limit 25 --enrich-petstock-barcodes --output data/petpost_royal_canin_sample.json
```

Key source surface:

- Public Algolia search endpoint used by PetPost's search UI: `https://GLT9BP6KCN-dsn.algolia.net/1/indexes/*/queries`
- Product index: `product_prod`
- PetPost public data exposes internal SKUs only, but many SKUs/objectIDs are shared with Petstock/Petspiration.
- `--enrich-petstock-barcodes` calls Petstock Algolia `getObject(<PetPost SKU>)` and copies validated Petstock `Barcode` values into PetPost offers when the shared SKU exists.
- Deep scope checked detail pages, `__NEXT_DATA__`, JSON-LD, Reviews.io and public GraphQL; no native PetPost GTIN/barcode route was found.

## Jumbo Pets

```bash
python3 scripts/extract_jumbopets.py --query "Royal Canin" --limit 25 --output data/jumbopets_royal_canin_sample.json
```

Key source surfaces:

- Public X-Cart listing/search pages.
- Product detail pages for schema/variant data.
- Important: the site mislabels internal alphanumeric SKUs such as `CFRC11275` as `gtin8`; extractor validates GTIN check digits and suppresses these false barcodes.

## 99PetShops

```bash
python3 scripts/extract_99petshops.py --brand "Royal Canin" --pages 1 --resolve-redirects --output data/99petshops_royal_canin_sample.json
python3 scripts/extract_99petshops.py --brand "Royal Canin" --pages 1 --limit-products 1 --scrape-offer-gtins --max-offer-details 30 --output data/99petshops_royal_canin_deep_sample.json --sleep 0
python3 scripts/analyze_99petshops.py data/99petshops_royal_canin_deep_sample.json --output data/99petshops_royal_canin_deep_analysis.json
```

Use it as a matched-offer seed source. For client-grade monitoring, verify high-priority offers from each competitor directly.

`--scrape-offer-gtins` resolves `/goto/...` outbound merchant pages and records validated GTIN candidates plus merchant-local identifiers when merchant detail pages expose them. Proven merchant patterns include Shopify public product JSON (`/products/<handle>.js` `variants[].barcode`/`sku`/variant IDs), BigCommerce `BCData.product_attributes` (`sku`, `upc`, `mpn`, `gtin`), numeric JSON-LD `gtin13`/`gtin*`, valid keyword-scoped `mpn`, and GTIN meta tags. Product-level `gtin` is only set when reliable single-GTIN offers agree; product-level `gtins` keeps the union of validated candidate GTINs from all offers.

Current Royal Canin Kitten deep sample: 28 offers, 7 with GTINs, 10 with merchant identifiers. GTIN evidence came from 6 Shopify `.js` product endpoints and 1 BigCommerce/HTML keyword route. Many unresolved `/goto` links hit 99PetShops Turnstile directly, so treat saved resolved merchant URLs as high-value seeds and retry/browser-capture when blocked.

## Barcode lookup probe

```bash
python3 scripts/probe_barcode_search.py 3182550732154 3182550706933 9003579010051 3182550702423 --output data/barcode_search_probe.json
```

Findings from the current probe:

- Petbarn supports barcode lookup through GraphQL `products(search: GTIN)`; validate returned variant `barcode`/`gtin` before accepting.
- Petstock does not support GTIN free-text search, but the public Algolia records expose `Barcode`; scan the catalogue/brand and match that validated field locally.
- Pet Circle `/v1_1/search/<GTIN>` returned no direct product rows; use catalogue search plus detail JSON-LD enrichment.
- PetPost Algolia free-text search returned zero for GTINs and has no native public barcode fields; use `--enrich-petstock-barcodes` to bridge shared Petstock/PetPost SKUs to Petstock `Barcode`.
- 99PetShops direct barcode query support is unproven because Turnstile appeared during probe; outbound merchant page extraction remains the useful route.
- Jumbo search/direct pages did not expose a true GTIN route.

## Public feed/export probe

```bash
python3 scripts/probe_public_feeds.py --output data/public_feed_probe_experiment.json
```

This probes robots.txt, sitemap variants, guessed Google Merchant/Meta/feed paths, Shopify-style JSON paths, BigCommerce-style catalogue paths, and homepage/Next.js manifests. Current findings are summarized in `data/public_feed_probe_report.md`: no first-party identifier-bearing Merchant/Meta/product feed was found for the main retailers; the useful new route is outbound Shopify merchant `/products/<handle>.js` barcode extraction via 99PetShops resolved offers.

## Product image barcode probe

```bash
uv run --with zxing-cpp --with pillow python scripts/probe_product_image_barcodes.py data/petbarn_royal_canin_sample.json data/petcircle_royal_canin_sample.json data/petstock_royal_canin_sample.json data/petpost_royal_canin_sample.json data/jumbopets_royal_canin_sample.json --limit-per-file 8 --output data/image_barcode_probe.json
```

Current result: 0 decoded barcodes from 74 public product images. Some image filenames contain valid-check-digit numeric tokens, but several are local SKUs that only look like GTINs, so treat `filename_gtin_candidates` as weak/corroborate-only evidence.

## GTIN link lookup

```bash
python3 scripts/lookup_gtin_links.py 3182550732154 --output data/lookup_3182550732154.json
python3 scripts/lookup_gtin_links.py 3182550702423 --output data/lookup_3182550702423.json
```

This scans extracted/enriched JSON files and returns every product/offer row that explicitly carries the GTIN. It is only as complete as the latest extraction set: run/enrich Petbarn, Pet Circle, Petstock, PetPost, 99PetShops outbound offers, etc. before treating it as coverage.

Current proof points:

- `3182550732154` returned Petbarn + Petstock links from the sample set.
- `3182550702423` returned 9 links: 99PetShops product/offer rows across Discount Pet Meds, YourPetPA, PeekAPaw, 77Paws, ADS Pet, Sparklet, Vets Love Pets, plus Pet Circle.

## GTIN coverage report

```bash
python3 scripts/gtin_coverage.py data/petbarn_royal_canin_sample.json data/petcircle_royal_canin_sample.json data/petstock_royal_canin_sample.json data/petpost_royal_canin_sample.json data/jumbopets_royal_canin_sample.json data/99petshops_royal_canin_gtin_sample.json --output data/gtin_coverage_sample.json
```
