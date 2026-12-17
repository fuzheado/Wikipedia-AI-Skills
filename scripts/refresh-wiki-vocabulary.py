#!/usr/bin/env python3
"""refresh-wiki-vocabulary.py — Capture MediaWiki vocabulary the skills rely on
into scripts/wiki-vocabulary.json (ground truth for verify-wiki-vocabulary.py).

Sources: `action=query&meta=siteinfo&siprop=languages|namespaces` on several wikis.

Namespace **ids are not project-wide**: Wikisource puts Page in 104 and Index in 106,
while en.wikipedia reserves 104 for nothing (`en.wikipedia` only). Capturing enwiki
alone made the verifier call Wikisource's own namespace id invalid, so the snapshot
unions the namespaces of every wiki the skills write for and records which wiki each
id came from. Language codes are unioned the same way (plus `mul`).

Recorded:
  languages   — every language code the captured wikis support (for
                `wikibase:language "…"` lists in SPARQL)
  namespaces  — namespace id -> name, unioned across the captured wikis
  wikis       — the source wikis, with each wiki's own namespaces (for reference)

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
WIKIS = (
    "en.wikipedia.org", "commons.wikimedia.org", "www.wikidata.org",
    "en.wikisource.org", "en.wiktionary.org", "en.wikivoyage.org", "meta.wikimedia.org",
)

UA = os.environ.get("WIKIMEDIA_USER_AGENT") or (
    "Wikipedia-AI-Skills/1.0 (https://github.com/fuzheado/Wikipedia-AI-Skills) "
    "refresh-wiki-vocabulary")


def _get(params: dict, api: str = API) -> dict:
    url = api + "?" + urllib.parse.urlencode(params)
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

    wikis: dict[str, dict] = {}
    languages: set[str] = {"mul"}
    namespaces: dict[str, str] = {}
    hosts = [args.api.split("/w/api.php")[0].replace("https://", "")] if args.api != API else list(WIKIS)
    for host in hosts:
        api = f"https://{host}/w/api.php"
        data = _get({"action": "query", "meta": "siteinfo",
                     "siprop": "languages|namespaces", "format": "json",
                     "formatversion": "2"}, api=api)
        query = data.get("query", {})
        langs = sorted(l["code"] for l in query.get("languages", []))
        ns = {str(v["id"]): v["name"] for v in (query.get("namespaces") or {}).values()}
        if not ns:
            print(f" WARN: {host} returned no namespaces — skipped", file=sys.stderr)
            continue
        wikis[host] = {"namespaces": ns}
        languages.update(langs)
        for k, v in ns.items():
            namespaces.setdefault(k, v)
        time.sleep(0.3)
    languages = sorted(languages)

    if not languages or not namespaces:
        print("ERROR: empty siteinfo response — not writing", file=sys.stderr)
        return 1

    snapshot = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generator": "scripts/refresh-wiki-vocabulary.py",
        "source": "action=query&meta=siteinfo&siprop=languages|namespaces on " + ", ".join(sorted(wikis) or ["(none)"]),
        "user_agent": UA,
        "note": ("Ground truth for MediaWiki language codes and namespace ids cited "
                 "in .claude/skills. Regenerate with scripts/refresh-wiki-vocabulary.py; "
                 "verify-wiki-vocabulary.py checks the docs against it offline."),
        "languages": languages,
        "namespaces": namespaces,
        "wikis": wikis,
    }
    OUT.write_text(json.dumps(snapshot, indent=1, sort_keys=True) + "\n")
    print(f"Registry written to {OUT}", file=sys.stderr)
    print(f" {len(languages)} languages, {len(namespaces)} namespaces from {len(wikis)} wiki(s)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
