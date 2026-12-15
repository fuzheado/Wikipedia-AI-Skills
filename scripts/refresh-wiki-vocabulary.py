#!/usr/bin/env python3
"""refresh-wiki-vocabulary.py — Capture MediaWiki vocabulary the skills rely on
into scripts/wiki-vocabulary.json (ground truth for verify-wiki-vocabulary.py).

Sources: `action=query&meta=siteinfo&siprop=languages|namespaces` on enwiki
(languages and namespace ids are project-wide, not enwiki-specific).

Recorded:
  languages   — every language code the MediaWiki site supports (for
                `wikibase:language "…"` lists in SPARQL)
  namespaces  — namespace id -> name (for `page_namespace = 14` style queries
                and prose)

Usage:
    python3 scripts/refresh-wiki-vocabulary.py
Writes: scripts/wiki-vocabulary.json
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
OUT = SCRIPT_DIR / "wiki-vocabulary.json"
API = "https://en.wikipedia.org/w/api.php"

UA = os.environ.get("WIKIMEDIA_USER_AGENT") or (
    "Wikipedia-AI-Skills/1.0 (https://github.com/fuzheado/Wikipedia-AI-Skills) "
    "refresh-wiki-vocabulary")


def _get(params: dict) -> dict:
    url = API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    last: Exception | None = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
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
    raise SystemExit(f"siteinfo failed after retries: {last}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--api", default=API, help="siteinfo source wiki (default enwiki)")
    args = ap.parse_args(argv)

    data = _get({"action": "query", "meta": "siteinfo",
                 "siprop": "languages|namespaces",
                 "format": "json", "formatversion": "2"})
    query = data.get("query", {})
    # siteinfo lists MediaWiki site languages; `mul` is the Wikibase
    # multilingual code used in wikibase:language lists (see verify-mul-labels.py)
    languages = sorted({l["code"] for l in query.get("languages", [])} | {"mul"})
    namespaces = {str(v["id"]): v["name"] for v in (query.get("namespaces") or {}).values()}
    if not languages or not namespaces:
        print("ERROR: empty siteinfo response — not writing", file=sys.stderr)
        return 1

    snapshot = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generator": "scripts/refresh-wiki-vocabulary.py",
        "source": f"{args.api} (action=query&meta=siteinfo&siprop=languages|namespaces)",
        "user_agent": UA,
        "note": ("Ground truth for MediaWiki language codes and namespace ids cited "
                 "in .claude/skills. Regenerate with scripts/refresh-wiki-vocabulary.py; "
                 "verify-wiki-vocabulary.py checks the docs against it offline."),
        "languages": languages,
        "namespaces": namespaces,
    }
    OUT.write_text(json.dumps(snapshot, indent=1, sort_keys=True) + "\n")
    print(f"Registry written to {OUT}", file=sys.stderr)
    print(f" {len(languages)} languages, {len(namespaces)} namespaces", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
