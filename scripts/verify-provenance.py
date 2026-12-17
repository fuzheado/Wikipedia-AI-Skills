#!/usr/bin/env python3
"""verify-provenance.py — Provenance lint for the skill corpus.

A skill that states a fact must be honest about when and how it was checked:

  1. FUTURE DATE — `last_verified: YYYY-MM-DD` must not be later than today.
  2. STALE FRONTMATTER — `last_verified` must be >= the most recent ISO date
     (YYYY-MM-DD) of any dated claim or source URL in the same file. A file
     that cites an observation made after its own last_verified date is
     internally inconsistent.
  3. UNATTRIBUTED VERSION — a SKILL.md that cites an SDK/CLI version
     (e.g. `pywikibot 11.6.0`, `Node 22.1`) must say where that version came
     from within the same paragraph (same or adjacent line): a "verified ..."
     / "observed YYYY-MM-DD" note, a URL, a changelog/release-history
     reference, or a `pip show`/`pip install` output. Version numbers without
     provenance rot silently.
  4. SOURCELESS REFERENCE — a references/*.md that makes numeric/dated claims
     but contains no http(s) source URL at all. Reported as a WARNING because
     some references are pure taxonomy tables where the parent SKILL.md holds
     the sources; warnings do not fail the run.

Usage:
    python3 scripts/verify-provenance.py
    python3 scripts/verify-provenance.py --json
    python3 scripts/verify-provenance.py --skills-dir .claude/skills
    python3 scripts/verify-provenance.py --today 2026-12-17

Exit codes: 0 = clean, 1 = provenance violations found (warnings alone do not
fail the run).
"""
import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"

LAST_VERIFIED_RE = re.compile(r"^last_verified:\s*(\S+)\s*$", re.MULTILINE)
ISO_DATE_RE = re.compile(r"\b(20\d\d-\d\d-\d\d)\b")
VERSION_RE = re.compile(
    r"\b(pywikibot|Pywikibot|mwparserfromhell|requests|flask|Flask|numpy|pandas|"
    r"node|Node|npm|pytest|pandoc|ImageMagick|whisper\.cpp|pattypan|"
    r"quickstatements|mint|Mint)\s+v?(\d+\.\d+(?:\.\d+)?)"
)
PROVENANCE_CUE_RE = re.compile(
    r"(?i)(verified|observed|measured|probed|tested|released|changelog|"
    r"release history|pip show|pip install|https?://|provenance|"
    r"as of \d{4}-\d{2}|checked against|per the .* release)"
)
CLAIM_RE = re.compile(
    r"(?i)(\b\d[\d,.]*\s*(?:req/s|req/h|requests?/(?:s|second|min|minute|h|hour)|"
    r"px|MB|GB|tokens?|seconds?|days?|edits?|%)\b)|"
    r"\b(verified|probed|measured|confirmed)\b[^\n]{0,20}\d"
)
SOURCE_URL_RE = re.compile(r"https?://")
SKIP_DIRS = {"__pycache__", ".git", "node_modules"}


def parse_date(text: str) -> date | None:
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def iter_files(skills_dir: Path):
    for path in sorted(skills_dir.rglob("*.md")):
        if path.is_file() and not any(part in SKIP_DIRS for part in path.parts):
            yield path


def scan_file(path: Path, today: date) -> tuple[list[dict], list[dict]]:
    violations: list[dict] = []
    warnings: list[dict] = []
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return violations, warnings
    lines = text.splitlines()
    is_skill = path.name == "SKILL.md"
    is_reference = path.parent.name == "references"

    # 1 + 2: last_verified sanity
    m = LAST_VERIFIED_RE.search(text)
    if m:
        raw = m.group(1).strip().strip('"\'')
        lv = parse_date(raw)
        if lv is None:
            violations.append({"file": str(path), "line": 0, "severity": "violation",
                               "rule": "bad-date",
                               "message": f"unparseable last_verified value: {raw!r}"})
        else:
            if lv > today:
                violations.append({"file": str(path), "line": 0, "severity": "violation",
                                   "rule": "future-date",
                                   "message": f"last_verified {raw} is in the future (today {today})"})
            newest = None
            for lineno, line in enumerate(lines, 1):
                if LAST_VERIFIED_RE.match(line):
                    continue
                for d in ISO_DATE_RE.findall(line):
                    if newest is None or d > newest:
                        newest = d
            if newest and newest > raw:
                violations.append({"file": str(path), "line": 0, "severity": "violation",
                                   "rule": "stale-frontmatter",
                                   "message": f"last_verified {raw} predates dated claim {newest} in the same file"})

    # 3: version citations need provenance (SKILL.md only)
    if is_skill:
        for lineno, line in enumerate(lines, 1):
            for vm in VERSION_RE.finditer(line):
                window = "\n".join(lines[max(0, lineno - 2):lineno + 1])
                if not PROVENANCE_CUE_RE.search(window):
                    violations.append({
                        "file": str(path), "line": lineno, "severity": "violation",
                        "rule": "unattributed-version",
                        "message": f"cites {vm.group(0)!r} without saying where the version came from",
                    })

    # 4: references without any source URL (warning only)
    if is_reference:
        has_claim = any(CLAIM_RE.search(line) for line in lines)
        if has_claim and not SOURCE_URL_RE.search(text):
            warnings.append({
                "file": str(path), "line": 0, "severity": "warning",
                "rule": "sourceless-reference",
                "message": "makes numeric/dated claims but contains no source URL",
            })
    return violations, warnings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    ap.add_argument("--today", default=None, help="override today's date (YYYY-MM-DD)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    today = parse_date(args.today) if args.today else date.today()
    if today is None:
        ap.error(f"--today must be YYYY-MM-DD, got {args.today!r}")

    files = list(iter_files(args.skills_dir))
    violations: list[dict] = []
    warnings: list[dict] = []
    for path in files:
        v, w = scan_file(path, today)
        violations.extend(v)
        warnings.extend(w)

    if args.json:
        print(json.dumps(violations + warnings, indent=2))
    else:
        for item in violations + warnings:
            tag = "x" if item["severity"] == "violation" else "!"
            loc = f"{item['file']}:{item['line']}" if item["line"] else item["file"]
            print(f"  {tag} {loc}  [{item['rule']}] {item['message']}")
        print(f"\n{len(files)} skill files scanned, {len(violations)} provenance "
              f"violation(s), {len(warnings)} warning(s).")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
