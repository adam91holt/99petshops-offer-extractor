#!/usr/bin/env python3
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable

# 99PetShops can intermittently return Cloudflare Turnstile to direct HTTP.
# Keep it in the pipeline when reachable, but don't make the whole local smoke
# fail if the direct route is blocked and a prior sample exists for match-seed.
COMMANDS = [
    {"cmd": [PY, "scripts/extract_petbarn.py", "--brand", "Royal Canin", "--limit", "5", "--enrich-jsonld", "--output", "data/petbarn_royal_canin_sample.json"]},
    {"cmd": [PY, "scripts/extract_petcircle.py", "--query", "Royal Canin", "--limit", "5", "--enrich-jsonld", "--output", "data/petcircle_royal_canin_sample.json"]},
    {"cmd": [PY, "scripts/extract_petstock.py", "--query", "Royal Canin", "--limit", "5", "--enrich-details", "--output", "data/petstock_royal_canin_sample.json"]},
    {"cmd": [PY, "scripts/extract_petpost.py", "--query", "Royal Canin", "--limit", "5", "--enrich-petstock-barcodes", "--output", "data/petpost_royal_canin_sample.json"]},
    {"cmd": [PY, "scripts/extract_jumbopets.py", "--query", "Royal Canin", "--limit", "5", "--output", "data/jumbopets_royal_canin_sample.json"]},
    {
        "cmd": [PY, "scripts/extract_99petshops.py", "--brand", "Royal Canin", "--pages", "1", "--limit-products", "1", "--scrape-offer-gtins", "--max-offer-details", "10", "--output", "data/99petshops_royal_canin_gtin_sample.json", "--sleep", "0"],
        "optional_output": "data/99petshops_royal_canin_gtin_sample.json",
        "optional_reason": "99PetShops direct HTTP can be blocked by Cloudflare Turnstile; use browser-backed capture or retry later.",
    },
    {"cmd": [PY, "scripts/build_match_seed.py", "--petbarn", "data/petbarn_royal_canin_sample.json", "--competitor", "data/petcircle_royal_canin_sample.json", "--competitor", "data/petstock_royal_canin_sample.json", "--competitor", "data/petpost_royal_canin_sample.json", "--competitor", "data/jumbopets_royal_canin_sample.json", "--competitor", "data/99petshops_royal_canin_gtin_sample.json", "--output", "data/match_seed_sample.json"]},
]


def main() -> int:
    warnings = []
    for spec in COMMANDS:
        cmd = spec["cmd"]
        proc = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True, timeout=240)
        if proc.stdout.strip():
            print(proc.stdout.strip())
        if proc.returncode != 0:
            optional_output = spec.get("optional_output")
            if optional_output and ROOT.joinpath(optional_output).exists():
                warning = {
                    "cmd": cmd[1:],
                    "returncode": proc.returncode,
                    "reason": spec.get("optional_reason"),
                    "using_existing_output": optional_output,
                    "stdout": proc.stdout.strip(),
                    "stderr": proc.stderr.strip(),
                }
                warnings.append(warning)
                print(json.dumps({"warning": warning}, indent=2))
                continue
            if proc.stderr:
                print(proc.stderr, file=sys.stderr)
            return proc.returncode
    summary = {}
    for path in ROOT.joinpath("data").glob("*_sample.json"):
        if path.name in {"match_seed_sample.json", "gtin_coverage_sample.json"}:
            continue
        data = json.loads(path.read_text())
        summary[data.get("source", path.stem)] = data.get("count") or len(data.get("products", []))
    print(json.dumps({"smoke": "ok", "counts": summary, "warnings": warnings}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
