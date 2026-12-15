#!/usr/bin/env python3
"""verify-wiki-vocabulary.py — Check MediaWiki vocabulary cited in the skills
against the ground-truth snapshot (scripts/wiki-vocabulary.json).

Catches the "invented vocabulary" class that the other verifiers do not see:

  1. LANGUAGE CODES — every code in a SPARQL `wikibase:language "…"` list must
     be a language the wiki supports (templated tokens such as `[AUTO_LANGUAGE]`,
     `%s`, `{user_lang}` are skipped)
  2. NAMESPACE IDS — `page_namespace = N`, `lt_namespace = N`, `namespace N`
     must be real namespace ids for the site

Offline: the snapshot comes from siteinfo (scripts/refresh-wiki-vocabulary.py).

Usage:
    python3 scripts/verify-wiki-vocabulary.py
    python3 scripts/verify-wiki-vocabulary.py --json
    python3 scripts/verify-wiki-vocabulary.py --max-age-days 0

Exit codes: 0 = clean, 1 = violations found.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"
DEFAULT_SNAPSHOT = SCRIPT_DIR / "wiki-vocabulary.json"

LANG_LIST_RE = re.compile(r'wikibase:language\s+"([^"]+)"')
NAMESPACE_RE = re.compile(r"(?:page_namespace|lt_namespace|namespace)\s*[= ]\s*(-?\d{1,2})\b")
TEMPLATED_RE = re.compile(r"[\[\]{}%<>]")


def load_snapshot(path: Path) -> dict:
    return json.loads(path.read_text())


def scan_file(path: Path, snapshot: dict) -> list[dict]:
    languages = set(snapshot.get("languages", []))
    namespaces = set(snapshot.get("namespaces", {}))
    problems: list[dict] = []
    for i, line in enumerate(path.read_text().splitlines(), 1):
        for m in LANG_LIST_RE.finditer(line):
            for code in re.split(r"[,\s]+", m.group(1).strip()):
                if not code or TEMPLATED_RE.search(code):
                    continue
                if code not in languages:
                    problems.append({"file": str(path), "line": i, "term": code,
                                     "reason": "unknown language code"})
        for m in NAMESPACE_RE.finditer(line):
            ns = m.group(1)
            if ns not in namespaces:
                problems.append({"file": str(path), "line": i, "term": ns,
                                 "reason": "unknown namespace id"})
    return problems


def snapshot_age_days(snapshot: dict) -> int | None:
    ts = snapshot.get("generated_at")
    if not ts:
        return None
    try:
        when = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - when).days


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--snapshot", type=Path, default=DEFAULT_SNAPSHOT)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--max-age-days", type=int, default=180,
                    help="warn when the snapshot is older than N days (0 = disable)")
    args = ap.parse_args(argv)

    snapshot = load_snapshot(args.snapshot)
    age = snapshot_age_days(snapshot)
    if args.max_age_days and age is not None and age > args.max_age_days:
        print(f"WARNING: wiki-vocabulary snapshot is {age} days old — run "
              f"scripts/refresh-wiki-vocabulary.py (last: {snapshot.get('generated_at')})",
              file=sys.stderr)

    md_files = sorted(args.skills_dir.rglob("*.md"))
    problems: list[dict] = []
    for md in md_files:
        problems.extend(scan_file(md, snapshot))

    if args.json:
        print(json.dumps(problems, indent=2))
    else:
        for p in problems:
            print(f"  x {p['file']}:{p['line']}  {p['term']}  ({p['reason']})")
        print(f"\n{len(md_files)} skill files scanned, {len(problems)} vocabulary violation(s).")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
