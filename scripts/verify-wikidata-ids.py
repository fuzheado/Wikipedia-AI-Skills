#!/usr/bin/env python3
"""verify-wikidata-ids.py — Check every Wikidata Q/P id cited in the skills
against the ground-truth snapshot (scripts/wikidata-surface.json).

Catches the "hallucinated identifier" class: `Q4200` instead of `Q42` (a digit
off), or a property id cited where an item belongs. The snapshot records
existence and entity type from a batched `wbgetentities` call
(scripts/refresh-wikidata-surface.py), so this check is fully offline.

Checks:
  1. every Q…/P… token in the docs is present in the snapshot
  2. an entry the snapshot marks missing (not on Wikidata) is a violation
  3. the entity type matches the prefix — Q = item, P = property
  4. (warning only) the snapshot is not older than --max-age-days

Usage:
    python3 scripts/verify-wikidata-ids.py
    python3 scripts/verify-wikidata-ids.py --json
    python3 scripts/verify-wikidata-ids.py --max-age-days 0   # disable staleness warning

Exit codes: 0 = clean, 1 = violations found.

Residual gap: this proves an id exists and is the right kind of entity — not
that it means what the prose claims it means. A valid-but-wrong QID passes.
To check meaning, ask the data which values a property actually uses with a
histogram query — see "Finding the legitimate values for a property" in
.claude/skills/wikimedia-commons-sdc/references/sdc-properties.md.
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
DEFAULT_SURFACE = SCRIPT_DIR / "wikidata-surface.json"

ID_RE = re.compile(r"\b([QP]\d{2,})\b")
EXPECTED_TYPE = {"Q": "item", "P": "property"}


def load_surface(path: Path) -> dict:
    return json.loads(path.read_text())


def collect_ids(skills_dir: Path) -> dict[str, list[str]]:
    """Map each cited id to the files that cite it."""
    found: dict[str, list[str]] = {}
    for md in sorted(skills_dir.rglob("*.md")):
        for qid in sorted(set(ID_RE.findall(md.read_text()))):
            found.setdefault(qid, []).append(str(md.relative_to(skills_dir.parent)))
    return found


def check(surface: dict, found: dict[str, list[str]]) -> list[dict]:
    ids = surface.get("ids", {})
    problems: list[dict] = []
    for qid, files in sorted(found.items()):
        where = files[0] + (f" (+{len(files) - 1} more)" if len(files) > 1 else "")
        entry = ids.get(qid)
        if entry is None:
            problems.append({
                "id": qid, "file": where,
                "reason": "not in wikidata-surface (run scripts/refresh-wikidata-surface.py)"})
            continue
        if entry.get("missing"):
            problems.append({"id": qid, "file": where,
                             "reason": "does not exist on Wikidata"})
            continue
        want = EXPECTED_TYPE.get(qid[0])
        got = entry.get("type")
        if want and got and got != want:
            problems.append({"id": qid, "file": where,
                             "reason": f"is a {got}, cited as a {want}"})
    return problems


def surface_age_days(surface: dict) -> int | None:
    ts = surface.get("generated_at")
    if not ts:
        return None
    try:
        when = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - when).days


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--surface", type=Path, default=DEFAULT_SURFACE)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--max-age-days", type=int, default=180,
                    help="warn when the snapshot is older than N days (0 = disable)")
    args = ap.parse_args(argv)

    surface = load_surface(args.surface)
    age = surface_age_days(surface)
    if args.max_age_days and age is not None and age > args.max_age_days:
        print(f"WARNING: wikidata surface is {age} days old — run "
              f"scripts/refresh-wikidata-surface.py to re-verify the ids "
              f"(last: {surface.get('generated_at')})", file=sys.stderr)

    found = collect_ids(args.skills_dir)
    problems = check(surface, found)

    if args.json:
        print(json.dumps(problems, indent=2))
    else:
        for p in problems:
            print(f"  x {p['id']} ({p['file']}): {p['reason']}")
        md_count = len(list(args.skills_dir.rglob("*.md")))
        print(f"\n{md_count} skill files scanned, {len(found)} distinct ids, "
              f"{len(problems)} violation(s) found.")

    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
