#!/usr/bin/env python3
"""refresh-wikidata-surface.py — Build the ground-truth surface for Wikidata
Q/P ids cited in the skills.

Every `Q…` (item) and `P…` (property) token in `.claude/skills/**/*.{md,py,sh,json}`
is recorded with whether it exists, its entity type, and its English/mul label,
aliases and description, from batched `wbgetentities` calls (50 ids per
request, the API maximum). Scripts and data files are scanned as well as docs:
a wrong id in a shipped script is the same defect as one in prose. Single-digit
ids (Q5 "human", P31 "instance of") are the most-cited ones and count too.

`verify-wikidata-ids.py` re-extracts the ids from the docs and checks them
against this snapshot offline, so a typo'd id — a digit off, or a property id
cited where an item belongs — fails CI instead of shipping silently. The
recorded labels/aliases let it also reject a **valid id with the wrong meaning**
(e.g. `| Q12136 | mountain |` when Q12136 is "disease").

Polite by construction: descriptive User-Agent, >=1.1s pacing between requests,
maxlag, exponential backoff on 429/5xx. An id that is out of range makes the
whole `wbgetentities` call answer `no-such-entity`; that id is recorded as
missing and the rest of the batch is retried.

Usage:
    python3 scripts/refresh-wikidata-surface.py
    python3 scripts/refresh-wikidata-surface.py --dry-run   # list ids, no network
Writes: scripts/wikidata-surface.json
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"
OUT = SCRIPT_DIR / "wikidata-surface.json"

API = "https://www.wikidata.org/w/api.php"
BATCH = 50
# Single-digit ids count: Q5 (human) and P31 (instance of) are the most-cited
# entities in the skills, and a `\d{2,}` pattern silently skips them.
ID_RE = re.compile(r"\b([QP]\d+)\b")
SCAN_SUFFIXES = {".md", ".py", ".sh", ".json"}
SKIP_DIR_NAMES = {"__pycache__", ".git", "node_modules"}

UA = os.environ.get("WIKIMEDIA_USER_AGENT") or (
    "Wikipedia-AI-Skills/1.0 (https://github.com/fuzheado/Wikipedia-AI-Skills) "
    "refresh-wikidata-surface")


def iter_files(skills_dir: Path):
    """Every scannable skill file: docs and shipped code/data alike."""
    for path in sorted(skills_dir.rglob("*")):
        if not path.is_file() or path.suffix not in SCAN_SUFFIXES:
            continue
        if any(part in SKIP_DIR_NAMES for part in path.parts):
            continue
        yield path


def collect_ids(skills_dir: Path) -> list[str]:
    ids: set[str] = set()
    for path in iter_files(skills_dir):
        ids.update(ID_RE.findall(path.read_text(encoding="utf-8", errors="replace")))
    return sorted(ids)


def _get(params: dict) -> dict:
    url = f"{API}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    last: Exception | None = None
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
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
    raise SystemExit(f"wbgetentities failed after retries: {last}")


def fetch_batch(ids: list[str], results: dict, depth: int = 0) -> None:
    """Record type/label/aliases/description or missing for each id."""
    data = _get({
        "action": "wbgetentities", "ids": "|".join(ids),
        "props": "info|labels|aliases|descriptions", "languages": "en|mul",
        "format": "json", "formatversion": "2", "maxlag": "5"})
    err = data.get("error")
    if err:
        code = err.get("code")
        bad = err.get("id")
        if code == "no-such-entity" and bad in ids and depth < 4:
            results[bad] = {"missing": True}
            rest = [i for i in ids if i != bad]
            if rest:
                fetch_batch(rest, results, depth + 1)
            return
        if code == "maxlag" and depth < 4:
            time.sleep(5)
            fetch_batch(ids, results, depth + 1)
            return
        raise SystemExit(f"unexpected wbgetentities error: {err}")
    for qid, ent in (data.get("entities") or {}).items():
        # wbgetentities signals absence with `"missing": ""` — an empty string,
        # which is falsy — so test for the key, not for truthiness.
        if "missing" in ent:
            results[qid] = {"missing": True}
            continue
        labels = ent.get("labels") or {}
        label = (labels.get("en") or labels.get("mul") or {}).get("value", "")
        aliases = [a.get("value", "") for a in (ent.get("aliases") or {}).get("en", [])]
        desc = ((ent.get("descriptions") or {}).get("en") or {}).get("value", "")
        results[qid] = {
            "type": ent.get("type", "unknown"),
            "label": label,
            "aliases": aliases,
            "description": desc,
        }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    ap.add_argument("--delay", type=float, default=1.1,
                    help="seconds between requests (Wikimedia etiquette; default 1.1)")
    ap.add_argument("--dry-run", action="store_true",
                    help="list the ids found, do not contact Wikidata")
    args = ap.parse_args(argv)

    ids = collect_ids(args.skills_dir)
    print(f"{len(ids)} distinct Q/P ids in {args.skills_dir}", file=sys.stderr)
    if args.dry_run:
        print(" ".join(ids))
        return 0

    results: dict[str, dict] = {}
    for i in range(0, len(ids), BATCH):
        fetch_batch(ids[i:i + BATCH], results)
        print(f" [{min(i + BATCH, len(ids))}/{len(ids)}] {len(results)} recorded",
              file=sys.stderr)
        if i + BATCH < len(ids):
            time.sleep(args.delay)

    snapshot = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generator": "scripts/refresh-wikidata-surface.py",
        "source": "wikidata.org wbgetentities (props=info)",
        "user_agent": UA,
        "note": ("Ground truth for Q/P ids cited in .claude/skills. Regenerate with "
                 "scripts/refresh-wikidata-surface.py; verify-wikidata-ids.py checks "
                 "the docs against it offline."),
        "ids": {k: results[k] for k in sorted(results)},
    }
    OUT.write_text(json.dumps(snapshot, indent=1, sort_keys=True) + "\n")
    missing = [k for k, v in results.items() if v.get("missing")]
    print(f"Registry written to {OUT}", file=sys.stderr)
    print(f" {len(results)} ids recorded, {len(missing)} missing"
          + (f": {missing[:10]}" if missing else ""), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
