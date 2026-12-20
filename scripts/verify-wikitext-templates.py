#!/usr/bin/env python3
"""verify-wikitext-templates.py — Check every wikitext template documented in
the skills against the ground-truth snapshot (scripts/template-snapshot.json).

Catches the "phantom template" class: `{{cite legislation}}`, `{{Infobox plant}}`
or `{{Column-start}}` look like real MediaWiki templates but are not — an agent
that pastes one produces a red-linked template in wikitext. The snapshot records
whether each documented name resolves (directly or via redirect) as
`Template:<name>` on any of the wikis the skills cover —

    en.wikipedia.org, commons.wikimedia.org, en.wiktionary.org,
    en.wikisource.org, en.wikivoyage.org, meta.wikimedia.org,
    www.mediawiki.org

— plus which wikis it was found on. It is built live by
scripts/refresh-template-snapshot.py, so this check is offline and records the
snapshot date in its summary.

Checks:
  1. every documented `{{Name}}` / `{{Name|…}}` in `.claude/skills/**/*.md` is
     present in the snapshot
  2. an entry the snapshot marks existing=false is a violation (with the list
     of wikis searched)
  3. (warning only) the snapshot is older than --max-age-days

Not extracted (see the refresh script): `{{{parameters}}}`, parser functions
(`{{#if:…}}`), magic words (`{{FULLPAGENAME}}`), code placeholders
(`{{param}}`, `{{YourTemplateName}}`, `{{Infobox ...}}`), language-code-like
names (`{{de}}`, `{{eh}}`) and tokens with markup characters. A short curated
set of demonstrative placeholder names that appear inside syntax examples
(`Outer`/`Inner` used to illustrate nesting, `Project/Navigation` in the
Translate extension examples, …) is skipped and counted, not silently dropped.

Escape hatch: a line that must cite a non-existent template on purpose gets the
marker `verify-wikitext-templates: allow`. Marked lines are counted and reported.

Usage:
    python3 scripts/verify-wikitext-templates.py
    python3 scripts/verify-wikitext-templates.py --json
    python3 scripts/verify-wikitext-templates.py --skills-dir .claude/skills
    python3 scripts/verify-wikitext-templates.py --max-age-days 0

Exit codes: 0 = clean, 1 = violations found.
"""
import argparse
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"
DEFAULT_SNAPSHOT = SCRIPT_DIR / "template-snapshot.json"

ALLOW_MARKER = "verify-wikitext-templates: allow"

# Names that appear in the docs as syntax demonstrations, not as template
# claims. Each is deliberate and counted in the summary; anything not listed
# here is checked against the snapshot.
PLACEHOLDER_NAMES = {
    "ASSESSMENT": "placeholder in a PageAssessments wikitext example",
    "BlogCard": "illustrative card-layout example in page-styling patterns",
    "Bool": "demonstrative boolean-display name in the doc-templates table",
    "Deepest": "nested-template example in the mwparserfromhell guide",
    "FeaturedCard": "illustrative card-layout example in page-styling patterns",
    "Infobox generic": "switch/#default example in the template-syntax guide",
    "Inner": "nested-template example in the mwparserfromhell guide",
    "Outer": "nested-template example in the mwparserfromhell guide",
    "Project/Box": "placeholder project page in the Translate examples",
    "Project/Labels": "placeholder project page in the Translate examples",
    "Project/Navigation": "placeholder project page in the Translate examples",
    "UnsavedWikitext": "placeholder parse text in an action=parse example",
}


def _load_refresh():
    """The extraction rules live in the refresh script so both stay in sync."""
    path = SCRIPT_DIR / "refresh-template-snapshot.py"
    spec = importlib.util.spec_from_file_location("refresh_template_snapshot", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


refresh = _load_refresh()


def iter_files(skills_dir: Path):
    for path in sorted(skills_dir.rglob("*.md")):
        if any(part in {"__pycache__", ".git", "node_modules"} for part in path.parts):
            continue
        yield path


def load_snapshot(path: Path) -> dict:
    return json.loads(path.read_text())


def collect_names(skills_dir: Path):
    """Map each documented template name to (file:line, allow-marked) locations.

    Returns (found, marked_lines, placeholders) where *placeholders* counts
    skipped demonstrative names.
    """
    found: dict[str, list[tuple[str, bool]]] = {}
    marked_lines: list[str] = []
    placeholders: set[str] = set()
    for path in iter_files(skills_dir):
        rel = str(path.relative_to(skills_dir.parent))
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), 1):
            marked = ALLOW_MARKER in line
            if marked:
                marked_lines.append(f"{rel}:{lineno}")
            for name in refresh.extract_names(line):
                if name in PLACEHOLDER_NAMES:
                    placeholders.add(name)
                    continue
                found.setdefault(name, []).append((f"{rel}:{lineno}", marked))
    return found, marked_lines, placeholders


def check(snapshot: dict, found: dict[str, list[tuple[str, bool]]],
          wikis: list[str] | None = None):
    templates = snapshot.get("templates", {})
    searched = wikis or snapshot.get("wikis", [])
    problems: list[dict] = []
    for name, locations in sorted(found.items()):
        live = [loc for loc, mark in locations if not mark]
        if not live:
            continue
        where = live[0] + (f" (+{len(live) - 1} more)" if len(live) > 1 else "")
        entry = templates.get(name)
        if entry is None:
            problems.append({
                "template": name, "file": where,
                "reason": "not in template-snapshot (run "
                          "scripts/refresh-template-snapshot.py)"})
            continue
        if not entry.get("existing"):
            problems.append({
                "template": name, "file": where,
                "reason": f"Template:{name} does not exist on any of "
                          f"{len(searched)} wikis ({', '.join(searched)})"})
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
        print(f"WARNING: template snapshot is {age} days old — run "
              f"scripts/refresh-template-snapshot.py to re-verify the names "
              f"(last: {snapshot.get('generated_at')})", file=sys.stderr)

    found, marked, placeholders = collect_names(args.skills_dir)
    problems = check(snapshot, found)
    files = list(iter_files(args.skills_dir))

    if args.json:
        print(json.dumps(problems, indent=2))
        for m in marked:
            print(f"(allow) {m} carries the '{ALLOW_MARKER}' marker",
                  file=sys.stderr)
    else:
        for p in problems:
            print(f"  x {p['template']} ({p['file']}): {p['reason']}")
        for m in marked:
            print(f"  (allow) {m} carries the '{ALLOW_MARKER}' marker")
        print(f"\n{len(files)} markdown files scanned, {len(found)} distinct template "
              f"names, {len(placeholders)} placeholder names skipped, "
              f"{len(marked)} allow-marked line(s), {len(problems)} violation(s) found.")
        print(f" Existence verified live at snapshot build ({snapshot.get('generated_at')}) "
              f"across {len(snapshot.get('wikis', []))} wikis.")

    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
