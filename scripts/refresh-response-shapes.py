#!/usr/bin/env python3
"""refresh-response-shapes.py — Record the real response shapes of the Action
API endpoints the skill scripts read (scripts/response-shapes.json).

Motivation: a script that reads `data["query"]["pagetriagelist"]` fails silently
(the `.get(…, [])` default swallows it) when the live API returns
`{"pagetriagelist": {"pages": [...]}}` at the top level. That bug class — a
dereference path that does not exist in the response — is invisible to type
checkers and to every other verifier in this repo.

Each recorded endpoint is fetched live with a minimal sample request; the JSON
response is reduced to a shape tree:

    dict            → {"key": <shape of value>, …}
    list            → [<shape of first element>]   (empty list → [])
    dict keyed by numeric ids (formatversion=1 `pages`) → treated as a list
    scalar          → "str" | "int" | "bool" | "null"

The `request` and `url` fields are recorded alongside so the shape is
reproducible and reviewable.

Usage:
    python3 scripts/refresh-response-shapes.py
    python3 scripts/refresh-response-shapes.py --dry-run
Writes: scripts/response-shapes.json
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
OUT = SCRIPT_DIR / "response-shapes.json"

UA = os.environ.get("WIKIMEDIA_USER_AGENT") or (
    "HermesAgent/1.0 (https://en.wikipedia.org/wiki/User:Fuzheado) wais-audit/1.0")

# endpoint key → (host, sample parameters)
SAMPLES = [
    ("pagetriagelist", "en.wikipedia.org",
     {"action": "pagetriagelist", "showunreviewed": 1, "limit": 1}),
    ("query+prop=revisions", "en.wikipedia.org",
     {"action": "query", "titles": "albert_einstein", "prop": "revisions",
      "rvprop": "ids|timestamp|user", "rvlimit": 1, "redirects": 1,
      "formatversion": 2}),
    ("query+prop=info", "en.wikipedia.org",
     {"action": "query", "titles": "albert_einstein|USA", "prop": "info",
      "inprop": "protection|url", "redirects": 1, "formatversion": 2}),
    ("query+prop=pageprops", "en.wikipedia.org",
     {"action": "query", "titles": "Albert Einstein", "prop": "pageprops",
      "ppprop": "wikibase_item", "formatversion": 2}),
    ("query+prop=extracts", "en.wikipedia.org",
     {"action": "query", "titles": "Albert Einstein", "prop": "extracts",
      "exintro": 1, "explaintext": 1, "formatversion": 2}),
    ("query+prop=imageinfo", "commons.wikimedia.org",
     {"action": "query", "titles": "File:Example.jpg",
      "prop": "imageinfo|categories|globalusage",
      "iiprop": "url|size|metadata", "redirects": 1, "formatversion": 2}),
    ("query+list=categorymembers", "commons.wikimedia.org",
     {"action": "query", "list": "categorymembers",
      "cmtitle": "Category:Images from Flickr", "cmlimit": 1, "formatversion": 2}),
    ("query+list=search", "en.wikipedia.org",
     {"action": "query", "list": "search", "srsearch": "Albert Einstein",
      "srlimit": 1, "formatversion": 2}),
    ("query+list=prefixsearch", "en.wikipedia.org",
     {"action": "query", "list": "prefixsearch", "pssearch": "Albert",
      "pslimit": 1, "formatversion": 2}),
    ("query+list=allpages", "en.wikipedia.org",
     {"action": "query", "list": "allpages", "apnamespace": 0, "aplimit": 1,
      "formatversion": 2}),
    ("query+list=recentchanges", "en.wikipedia.org",
     {"action": "query", "list": "recentchanges", "rclimit": 1,
      "formatversion": 2}),
    ("query+list=users", "en.wikipedia.org",
     {"action": "query", "list": "users", "ususers": "Jimbo Wales",
      "formatversion": 2}),
    ("query+list=random", "en.wikipedia.org",
     {"action": "query", "list": "random", "rnnamespace": 0, "rnlimit": 1,
      "formatversion": 2}),
    ("query+meta=tokens", "en.wikipedia.org",
     {"action": "query", "meta": "tokens", "type": "csrf", "formatversion": 2}),
    ("query+meta=userinfo", "en.wikipedia.org",
     {"action": "query", "meta": "userinfo", "uiprop": "rights|groups",
      "formatversion": 2}),
    ("query+meta=siteinfo", "en.wikipedia.org",
     {"action": "query", "meta": "siteinfo", "siprop": "general|namespaces",
      "formatversion": 2}),
    ("parse", "en.wikipedia.org",
     {"action": "parse", "page": "Albert Einstein",
      "prop": "wikitext|templates|sections|text", "formatversion": 2}),
    ("wbgetentities", "www.wikidata.org",
     {"action": "wbgetentities", "ids": "Q42",
      "props": "labels|descriptions|claims|sitelinks", "languages": "en"}),
    ("wbsearchentities", "www.wikidata.org",
     {"action": "wbsearchentities", "search": "Douglas Adams",
      "language": "en", "limit": 1}),
    ("wbgetclaims", "www.wikidata.org",
     {"action": "wbgetclaims", "entity": "Q42", "property": "P31"}),
]

# Requests whose response is merged into an existing endpoint's shape (the API
# returns csrftoken or logintoken depending on `type`, never both at once).
MERGES = [
    ("query+meta=tokens", "en.wikipedia.org",
     {"action": "query", "meta": "tokens", "type": "login", "formatversion": 2}),
]


def merge_shapes(a, b):
    """Union two shape trees (keys seen in either sample are valid)."""
    if isinstance(a, dict) and isinstance(b, dict):
        out = {k: a[k] for k in a}
        for k, v in b.items():
            out[k] = merge_shapes(out[k], v) if k in out else v
        return out
    if isinstance(a, list) and isinstance(b, list):
        if a and b:
            return [merge_shapes(a[0], b[0])]
        return a or b
    return a if a == b else "any"


def shape_of(value):
    if isinstance(value, dict):
        if value and all(str(k).isdigit() for k in value):
            return [shape_of(next(iter(value.values())))]
        return {k: shape_of(v) for k, v in value.items()}
    if isinstance(value, list):
        return [shape_of(value[0])] if value else []
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if value is None:
        return "null"
    return "str"


def fetch(host: str, params: dict) -> dict:
    q = dict(params)
    q.setdefault("format", "json")
    url = f"https://{host}/w/api.php?" + urllib.parse.urlencode(q)
    for attempt in range(4):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504):
                time.sleep(float(e.headers.get("Retry-After") or 2 ** attempt + 1))
                continue
            raise
        except urllib.error.URLError:
            time.sleep(2 ** attempt)
    raise SystemExit(f"response sample failed: {url}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true",
                    help="list the sample requests, do not contact the APIs")
    ap.add_argument("--delay", type=float, default=0.6,
                    help="seconds between requests (default 0.6)")
    args = ap.parse_args(argv)

    if args.dry_run:
        for key, host, params in SAMPLES:
            print(key, host, params)
        return 0

    endpoints = {}
    for i, (key, host, params) in enumerate(SAMPLES):
        params = dict(params, format="json")
        data = fetch(host, params)
        if "error" in data and "code" in data["error"]:
            print(f" skip {key}: API error {data['error']}", file=sys.stderr)
            continue
        endpoints[key] = {
            "host": host,
            "request": params,
            "url": f"https://{host}/w/api.php?" + urllib.parse.urlencode(params),
            "shape": shape_of(data),
        }
        print(f" recorded {key}", file=sys.stderr)
        if i + 1 < len(SAMPLES):
            time.sleep(args.delay)

    for key, host, params in MERGES:
        params = dict(params, format="json")
        data = fetch(host, params)
        if key not in endpoints or "error" in data:
            print(f" skip merge {key}", file=sys.stderr)
            continue
        endpoints[key]["shape"] = merge_shapes(endpoints[key]["shape"], shape_of(data))
        endpoints[key].setdefault("merged_requests", []).append(params)
        time.sleep(args.delay)

    snapshot = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generator": "scripts/refresh-response-shapes.py",
        "source": ("live MediaWiki Action API responses (example.com-style sample "
                   "requests listed per endpoint under `url`)"),
        "user_agent": UA,
        "note": ("Ground truth for response dereference paths used by skill "
                 "scripts. `error`, `continue` and `batchcomplete` are present "
                 "on responses only in the relevant conditions; the verifier "
                 "tolerates them everywhere. Regenerate with "
                 "scripts/refresh-response-shapes.py."),
        "endpoints": endpoints,
    }
    OUT.write_text(json.dumps(snapshot, indent=1, sort_keys=True) + "\n")
    print(f"Snapshot written to {OUT} ({len(endpoints)} endpoints)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
