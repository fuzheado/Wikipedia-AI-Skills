#!/usr/bin/env python3
"""refresh-sql-schema.py — Build the offline SQL schema snapshot used by
verify-sql-schema.py (scripts/sql-schema.json).

Sources (all public, recorded with URL and fetch date in the snapshot):

  * MediaWiki core schema — https://raw.githubusercontent.com/wikimedia/mediawiki/master/sql/tables.json
    The machine-readable source that https://www.mediawiki.org/wiki/Manual:Database_layout
    (the "Database layout" manual page) points at for the core tables' SQL.
  * PageAssessments extension — .../mediawiki-extensions-PageAssessments/master/db/tables.json
  * PageTriage extension — .../mediawiki-extensions-PageTriage/master/sql/tables.json
  * Wiki replica index views — `revision_userindex` is a filter view over the
    `revision` table on the analytics replicas (see
    https://wikitech.wikimedia.org/wiki/Help:Toolforge/Database, which uses it
    in its own examples); its columns mirror `revision`.

The snapshot records, per table, its column names and which source it came
from. Tables are listed with `columns_verified: true` only when the columns come
from a schema definition file; MySQL/MariaDB system schemas that queries may
legitimately read (`information_schema`) are listed under `system_schemas` so
the verifier can skip them instead of flagging them as unknown.

Usage:
    python3 scripts/refresh-sql-schema.py
    python3 scripts/refresh-sql-schema.py --dry-run
Writes: scripts/sql-schema.json
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
OUT = SCRIPT_DIR / "sql-schema.json"

UA = os.environ.get("WIKIMEDIA_USER_AGENT") or (
    "HermesAgent/1.0 (https://en.wikipedia.org/wiki/User:Fuzheado) wais-audit/1.0")

SOURCES = [
    {
        "key": "mediawiki-core",
        "name": "MediaWiki core schema (sql/tables.json)",
        "url": "https://raw.githubusercontent.com/wikimedia/mediawiki/master/sql/tables.json",
        "doc_url": "https://www.mediawiki.org/wiki/Manual:Database_layout",
    },
    {
        "key": "PageAssessments",
        "name": "PageAssessments extension schema (db/tables.json)",
        "url": "https://raw.githubusercontent.com/wikimedia/mediawiki-extensions-PageAssessments/master/db/tables.json",
        "doc_url": "https://www.mediawiki.org/wiki/Extension:PageAssessments",
    },
    {
        "key": "PageTriage",
        "name": "PageTriage extension schema (sql/tables.json)",
        "url": "https://raw.githubusercontent.com/wikimedia/mediawiki-extensions-PageTriage/master/sql/tables.json",
        "doc_url": "https://www.mediawiki.org/wiki/Extension:PageTriage",
    },
]

# Replica views: columns mirror the base table (they are filtered copies).
REPLICA_VIEWS = {
    "revision_userindex": {
        "base": "revision",
        "source": "wiki replicas (index view)",
        "doc_url": "https://wikitech.wikimedia.org/wiki/Help:Toolforge/Database",
        "note": ("analytics-replica view over `revision` with the user index; "
                 "same columns as revision"),
    },
}

SYSTEM_SCHEMAS = ["information_schema", "performance_schema", "mysql", "sys"]


def fetch_json(url: str) -> dict | list:
    for attempt in range(4):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504):
                time.sleep(float(e.headers.get("Retry-After") or 2 ** attempt + 1))
                continue
            raise SystemExit(f"HTTP {e.code} fetching {url}")
        except urllib.error.URLError:
            time.sleep(2 ** attempt)
    raise SystemExit(f"failed fetching {url}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true",
                    help="print the source URLs, do not fetch")
    args = ap.parse_args(argv)

    if args.dry_run:
        for s in SOURCES:
            print(s["key"], s["url"])
        for view, meta in REPLICA_VIEWS.items():
            print(view, "view over", meta["base"], meta["doc_url"])
        return 0

    fetched_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tables: dict[str, dict] = {}
    recorded_sources = []

    for src in SOURCES:
        data = fetch_json(src["url"])
        count = 0
        for table in data:
            name = table.get("name")
            if not name:
                continue
            columns = sorted({c["name"] for c in table.get("columns", []) if c.get("name")})
            tables[name] = {
                "columns": columns,
                "source": src["key"],
                "source_url": src["url"],
                "columns_verified": True,
            }
            count += 1
        recorded_sources.append({
            "key": src["key"], "name": src["name"], "url": src["url"],
            "doc_url": src["doc_url"], "fetched_at": fetched_at,
            "tables": count,
        })
        print(f" {src['key']}: {count} tables", file=sys.stderr)
        time.sleep(0.5)

    for view, meta in REPLICA_VIEWS.items():
        base = tables.get(meta["base"])
        if not base:
            print(f" WARNING: base table {meta['base']} missing for {view}", file=sys.stderr)
            continue
        tables[view] = {
            "columns": list(base["columns"]),
            "source": meta["source"],
            "source_url": meta["doc_url"],
            "columns_verified": True,
            "view_over": meta["base"],
            "note": meta["note"],
        }

    snapshot = {
        "generated_at": fetched_at,
        "generator": "scripts/refresh-sql-schema.py",
        "sources": recorded_sources,
        "system_schemas": SYSTEM_SCHEMAS,
        "note": ("Offline schema snapshot for SQL written in .claude/skills. "
                 "Tables are core MediaWiki tables plus the extension tables and "
                 "replica views listed in `sources`; each table records where its "
                 "columns came from. `columns_verified: false` would mean the table "
                 "name is known but its columns are not authoritative."),
        "tables": {k: tables[k] for k in sorted(tables)},
    }
    OUT.write_text(json.dumps(snapshot, indent=1, sort_keys=True) + "\n")
    print(f"Snapshot written to {OUT} ({len(tables)} tables)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
