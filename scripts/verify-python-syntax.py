#!/usr/bin/env python3
"""verify-python-syntax.py — Every `.py` shipped under `.claude/skills/**` must compile.

Why this exists: an asset that does not parse cannot run, and nothing else in CI
notices. `verify-snippets.py` parses fenced code blocks, not files;
`verify-script-guards.py` runs scripts bare, and a script that dies with an
IndentationError exits nonzero with output — which the guard reads as "it printed
something and refused to work", i.e. a pass. That combination let a broken
`assets/api_selector.py` (duplicate assignment lines at the wrong indent) reach
`main` while all twelve verifiers reported clean.

A prose file with a `.py` extension is not a bug: two Toolforge templates are
written as instructions with fenced code inside, and they are listed in EXEMPT
with a reason. Anything else failing to compile is a violation.

Usage:
    python3 scripts/verify-python-syntax.py
    python3 scripts/verify-python-syntax.py --skills-dir .claude/skills
    python3 scripts/verify-python-syntax.py --json
    python3 scripts/verify-python-syntax.py --list-exempt

Exit codes: 0 = clean, 1 = violations found.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

# Relative to the skills directory. Each entry needs a reason.
EXEMPT: dict[str, str] = {
    "toolforge-python/assets/cron-template.py":
        "prose template: instructions plus a fenced code block, copied by the reader",
    "toolforge-python/assets/flask-app-template.py":
        "prose template: instructions plus a fenced code block, copied by the reader",
}


def check(skills_dir: pathlib.Path) -> tuple[list[dict], int, list[str]]:
    """Return (violations, files_checked, exempted_paths)."""
    violations: list[dict] = []
    checked = 0
    exempted: list[str] = []
    for path in sorted(skills_dir.rglob("*.py")):
        rel = str(path.relative_to(skills_dir))
        if rel in EXEMPT:
            exempted.append(rel)
            continue
        checked += 1
        source = path.read_text(encoding="utf-8", errors="replace")
        try:
            compile(source, str(path), "exec")
        except SyntaxError as exc:
            violations.append({
                "file": str(path),
                "line": exc.lineno or 0,
                "rule": type(exc).__name__,
                "why": (exc.msg or "").strip(),
                "text": (exc.text or "").strip()[:160],
            })
    return violations, checked, exempted


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compile every skill .py file.")
    ap.add_argument("--skills-dir", default=".claude/skills")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--list-exempt", action="store_true")
    args = ap.parse_args(argv)

    if args.list_exempt:
        for rel, why in EXEMPT.items():
            print(f"{rel}\n    {why}")
        return 0

    skills_dir = pathlib.Path(args.skills_dir)
    if not skills_dir.is_dir():
        print(f"skills dir not found: {skills_dir}", file=sys.stderr)
        return 2

    violations, checked, exempted = check(skills_dir)

    if args.json:
        print(json.dumps({"skills_dir": str(skills_dir), "files_checked": checked,
                          "exempt": exempted, "violations": violations}, indent=2))
    else:
        for v in violations:
            print(f"{v['file']}:{v['line']}: {v['rule']} — {v['why']}")
            if v["text"]:
                print(f"    {v['text']}")
        print(f"{checked} python file(s) compiled, {len(violations)} syntax violation(s), "
              f"{len(exempted)} exempt (prose templates, see --list-exempt)")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
