#!/usr/bin/env python3
"""property-histogram.py — what values does a Wikidata property actually take?

Ask the data instead of guessing a property's "common values". This runs a
histogram of the values used with a property and prints them with counts and
labels, against the right dataset:

    commons   -> https://qlever.dev/api/wikimedia-commons  (Structured Data on
                 Commons / MediaInfo entities — what SDC properties like
                 P6216, P275, P7482 actually take on Commons files)
    wikidata  -> https://query-next.wikidata.org/sparql    (QLever; the legacy
                 query.wikidata.org times out on this aggregation)

These two datasets are NOT interchangeable: a property value popular on
Wikidata items can have zero uses on Commons files (and vice versa). Pick the
one matching where your claim applies.

Examples:
    python3 scripts/property-histogram.py --property P6216 --dataset commons
    python3 scripts/property-histogram.py --property P275 --dataset commons --limit 20
    python3 scripts/property-histogram.py --property P106 --property P31 --dataset wikidata

A value that never appears in the histogram is a guess, not a value.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ENDPOINTS = {
    "commons": "https://qlever.dev/api/wikimedia-commons",
    "wikidata": "https://query-next.wikidata.org/sparql",
}
UA = os.environ.get("WIKIMEDIA_USER_AGENT") or (
    "Wikipedia-AI-Skills/1.0 (https://github.com/fuzheado/Wikipedia-AI-Skills) "
    "property-histogram")


def _get(url: str) -> dict:
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept": "application/sparql-results+json"})
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (429, 500, 502, 503, 504):
                wait = float(e.headers.get("Retry-After") or 2 ** attempt + 1)
                print(f" {e.code} — backing off {wait:.0f}s", file=sys.stderr)
                time.sleep(wait)
                continue
            raise
        except urllib.error.URLError as e:
            last = e
            time.sleep(2 ** attempt)
    raise SystemExit(f"query failed after retries: {last}")


def histogram_sql(prop: str, limit: int) -> str:
    return (
        "PREFIX wdt: <http://www.wikidata.org/prop/direct/>\n"
        "SELECT ?q (COUNT(?q) AS ?count) WHERE {\n"
        f"    ?item wdt:{prop} ?q .\n"
        "}\n"
        "GROUP BY ?q\n"
        "ORDER BY DESC (?count)\n"
        f"LIMIT {limit}")


def histogram(prop: str, dataset: str, limit: int) -> list[tuple[str, int]]:
    url = ENDPOINTS[dataset] + "?" + urllib.parse.urlencode(
        {"query": histogram_sql(prop, limit)})
    data = _get(url)
    return [(b["q"]["value"].rsplit("/", 1)[-1], int(b["count"]["value"]))
            for b in data["results"]["bindings"]]


def fetch_labels(ids: list[str]) -> dict[str, str]:
    """English (or `mul`) labels from Wikidata; best effort."""
    out: dict[str, str] = {}
    for i in range(0, len(ids), 40):
        params = urllib.parse.urlencode({
            "action": "wbgetentities", "ids": "|".join(ids[i:i + 40]),
            "props": "labels", "languages": "en|mul", "format": "json",
            "formatversion": "2", "maxlag": "5"})
        try:
            data = _get("https://www.wikidata.org/w/api.php?" + params)
        except Exception:
            continue
        for qid, ent in (data.get("entities") or {}).items():
            lab = (ent.get("labels", {}).get("en")
                   or ent.get("labels", {}).get("mul") or {}).get("value", "")
            if lab:
                out[qid] = lab
        time.sleep(1.1)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--property", action="append", required=True,
                    help="property id, e.g. P6216 (repeatable)")
    ap.add_argument("--dataset", choices=sorted(ENDPOINTS), default="commons",
                    help="which dataset holds the statements (default: commons)")
    ap.add_argument("--limit", type=int, default=15, help="values to show (default 15)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    payload = {}
    for prop in args.property:
        rows = histogram(prop, args.dataset, args.limit)
        labels = fetch_labels([q for q, _ in rows])
        payload[prop] = [{"qid": q, "count": n, "label": labels.get(q, "")} for q, n in rows]
        if not args.json:
            print(f"{prop} on {args.dataset} (top {len(rows)}):")
            for q, n in rows:
                print(f"  {n:>12,}  {q:<12} {labels.get(q, '')[:60]}")
            print()
    if args.json:
        print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
