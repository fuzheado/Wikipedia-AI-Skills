#!/usr/bin/env python3
"""verify-phabricator-ids.py — Check every Phabricator task id cited in the
skills against the ground-truth snapshot (scripts/phabricator-snapshot.json).

Catches the "invented task id" class: a `T…` handle in prose, a table or a
shipped script that points at no task (a digit off, or a plausible-looking
number that was never filed). The snapshot records existence and title for
every id, fetched live by scripts/refresh-phabricator-snapshot.py — via the
public `maniphest.search` API when a Conduit token was available, otherwise via
the public task page https://phabricator.wikimedia.org/T<id>. This check is
offline against that snapshot and records in its summary how the snapshot was
built (see the snapshot's `method` / `api_authenticated` fields).

Checks:
  1. every `T…` token in any scanned skill file is present in the snapshot
  2. an entry the snapshot marks missing (404 / no such task) is a violation
  3. (warning only) the snapshot is older than --max-age-days

Escape hatch: a deliberate placeholder such as `T12345` in an example URL keeps
passing (it names a real task); a line that must cite a non-existent id on
purpose gets the marker `verify-phabricator-ids: allow` at the end of the line.
Marked lines are counted and reported.

Usage:
    python3 scripts/verify-phabricator-ids.py
    python3 scripts/verify-phabricator-ids.py --json
    python3 scripts/verify-phabricator-ids.py --skills-dir .claude/skills
    python3 scripts/verify-phabricator-ids.py --max-age-days 0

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
DEFAULT_SNAPSHOT = SCRIPT_DIR / "phabricator-snapshot.json"

ALLOW_MARKER = "verify-phabricator-ids: allow"

ID_RE = re.compile(r"\b(T[1-9]\d{2,8})\b")
SCAN_SUFFIXES = {".md", ".py", ".sh", ".json"}
SKIP_DIR_NAMES = {"__pycache__", ".git", "node_modules"}


def iter_files(skills_dir: Path):
    """Every scannable skill file: docs and shipped code/data alike."""
    for path in sorted(skills_dir.rglob("*")):
        if not path.is_file() or path.suffix not in SCAN_SUFFIXES:
            continue
        if any(part in SKIP_DIR_NAMES for part in path.parts):
            continue
        yield path


def load_snapshot(path: Path) -> dict:
    return json.loads(path.read_text())


def collect_ids(skills_dir: Path) -> dict[str, list[tuple[str, bool]]]:
    """Map each cited task id to (file:line, allow-marked) locations."""
    found: dict[str, list[tuple[str, bool]]] = {}
    for path in iter_files(skills_dir):
        rel = str(path.relative_to(skills_dir.parent))
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            marked = ALLOW_MARKER in line
            for tid in sorted(set(ID_RE.findall(line))):
                found.setdefault(tid, []).append((f"{rel}:{lineno}", marked))
    return found


def check(snapshot: dict, found: dict[str, list[tuple[str, bool]]]):
    """Return (problems, marked) for every cited id."""
    ids = snapshot.get("ids", {})
    problems: list[dict] = []
    marked: list[str] = []
    for tid, locations in sorted(found.items()):
        live = [(loc, mark) for loc, mark in locations if not mark]
        marked.extend(loc for loc, mark in locations if mark)
        if not live:
            continue
        where = live[0][0] + (f" (+{len(live) - 1} more)" if len(live) > 1 else "")
        entry = ids.get(tid)
        if entry is None:
            problems.append({
                "id": tid, "file": where,
                "reason": "not in phabricator-snapshot (run "
                          "scripts/refresh-phabricator-snapshot.py)"})
            continue
        if entry.get("missing"):
            problems.append({
                "id": tid, "file": where,
                "reason": "does not exist on phabricator.wikimedia.org "
                          f"(snapshot http_status={entry.get('http_status')})"})
    return problems, marked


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
        print(f"WARNING: phabricator snapshot is {age} days old — run "
              f"scripts/refresh-phabricator-snapshot.py to re-verify the ids "
              f"(last: {snapshot.get('generated_at')})", file=sys.stderr)

    found = collect_ids(args.skills_dir)
    problems, marked = check(snapshot, found)
    files = list(iter_files(args.skills_dir))

    if args.json:
        print(json.dumps(problems, indent=2))
        for m in marked:
            print(f"(allow) {m} carries the '{ALLOW_MARKER}' marker",
                  file=sys.stderr)
    else:
        for p in problems:
            print(f"  x {p['id']} ({p['file']}): {p['reason']}")
        for m in marked:
            print(f"  (allow) {m} carries the '{ALLOW_MARKER}' marker")
        print(f"\n{len(files)} skill files scanned, {len(found)} distinct task ids, "
              f"{len(marked)} allow-marked line(s), {len(problems)} violation(s) found.")
        print(f" Existence verified live at snapshot build ({snapshot.get('generated_at')}): "
              f"{snapshot.get('method', 'unknown method')}.")

    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
