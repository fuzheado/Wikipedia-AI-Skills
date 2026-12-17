#!/usr/bin/env python3
"""verify-version-claims.py — Check that every tool-version claim in the skills
is attributable and internally consistent. Fully offline.

Two bug classes are caught here:

  1. UNATTRIBUTED CLAIM — the doc states a tool/package/runtime version
     (`flask==3.1.0`, `pywikibot 11.6.0`, `Python 3.10+`, `python3.11` default)
     but the file carries no source URL and no date at all, so a reader cannot
     tell what the claim was verified against or when. Attribution is assessed
     per file: the file must contain at least one `http(s)://` URL or an ISO
     date (`YYYY-MM-DD`; the `last_verified` frontmatter counts as the date the
     content was reviewed).
  2. CONTRADICTED PIN — the same package is pinned to two different versions in
     two different files (e.g. a SKILL.md snippet says `flask==3.1.0` and
     `assets/requirements-template.txt` says `flask==3.2.0`), or two files both
     call different `python3.N` runtimes the *default*. Historical bug notes
     (`pywikibot 11.6.0 crashes on…`) and feature thresholds
     (`Pywikibot 9.0+`) name versions without pinning them and are not
     contradictions.

Claim shapes extracted:
  * pins            `pkg==1.2.3` (requirements snippets and `.txt` assets)
  * requirements    `Python 3.10+`, `Python 3.11`
  * tool versions   `pywikibot 11.6.0`, `toolforge 1.2.3`, …
  * runtime default `python3.11 … (default)` / `default … python3.11`

Escape hatch: a line that must state an unattributed version or a deliberate
mismatched pin gets the marker `verify-version-claims: allow`. Marked lines are
counted and reported.

Usage:
    python3 scripts/verify-version-claims.py
    python3 scripts/verify-version-claims.py --json
    python3 scripts/verify-version-claims.py --skills-dir .claude/skills

Exit codes: 0 = clean, 1 = violations found.
"""
import argparse
import json
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"

ALLOW_MARKER = "verify-version-claims: allow"
SCAN_SUFFIXES = {".md", ".txt"}
SKIP_DIR_NAMES = {"__pycache__", ".git", "node_modules"}

URL_RE = re.compile(r"https?://")
DATE_RE = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")

PIN_RE = re.compile(r"\b([a-zA-Z][\w.-]*)\s*==\s*([0-9]+\.[0-9]+(?:\.[0-9]+)?)\b")
PY_MIN_RE = re.compile(r"\bPython\s+([0-9]+\.[0-9]+)\+?")
TOOL_RE = re.compile(
    r"\b(pywikibot|toolforge|flask|gunicorn|requests|pymysql|django|node|npm|jq|uv|pytest)"
    r"\s+v?([0-9]+\.[0-9]+(?:\.[0-9]+)?)\b", re.I)
PY_DEFAULT_RE = re.compile(
    r"python3\.(\d+)[^\n]{0,60}?\bdefault\b|\bdefault\b[^\n]{0,60}?python3\.(\d+)")


def iter_files(skills_dir: Path):
    for path in sorted(skills_dir.rglob("*")):
        if not path.is_file() or path.suffix not in SCAN_SUFFIXES:
            continue
        if any(part in SKIP_DIR_NAMES for part in path.parts):
            continue
        if path.suffix == ".txt" and "requirement" not in path.name.lower():
            continue
        yield path


def collect_claims(skills_dir: Path):
    """Return (claims, marked_lines). Each claim: kind, name, version, file, line, raw."""
    claims, marked = [], []
    for path in iter_files(skills_dir):
        rel = str(path.relative_to(skills_dir.parent))
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), 1):
            if ALLOW_MARKER in line:
                marked.append(f"{rel}:{lineno}")
                continue
            for m in PIN_RE.finditer(line):
                claims.append({"kind": "pin", "name": m.group(1).lower(),
                               "version": m.group(2), "file": rel, "line": lineno,
                               "raw": m.group(0)})
            for m in PY_MIN_RE.finditer(line):
                claims.append({"kind": "requirements", "name": "python",
                               "version": m.group(1), "file": rel, "line": lineno,
                               "raw": m.group(0)})
            for m in TOOL_RE.finditer(line):
                claims.append({"kind": "tool", "name": m.group(1).lower(),
                               "version": m.group(2), "file": rel, "line": lineno,
                               "raw": m.group(0)})
            for m in PY_DEFAULT_RE.finditer(line):
                minor = m.group(1) or m.group(2)
                claims.append({"kind": "runtime-default", "name": "python3",
                               "version": f"3.{minor}", "file": rel, "line": lineno,
                               "raw": m.group(0).strip()})
    return claims, marked


def check(skills_dir: Path, claims: list[dict]) -> list[dict]:
    problems: list[dict] = []
    file_text = {}

    def attributed(rel: str) -> bool:
        if rel not in file_text:
            p = skills_dir.parent / rel
            t = p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""
            file_text[rel] = bool(URL_RE.search(t) or DATE_RE.search(t))
        return file_text[rel]

    # 1. attribution — file-level
    seen = set()
    for c in claims:
        if attributed(c["file"]):
            continue
        key = (c["file"], c["line"], c["raw"])
        if key in seen:
            continue
        seen.add(key)
        problems.append({
            "kind": "unattributed",
            "file": f"{c['file']}:{c['line']}",
            "reason": (f"version claim {c['raw']!r} in a file with no source URL "
                       f"and no date (add a citation URL or a YYYY-MM-DD date)")})

    # 2. contradiction — same pinned name, different values in different files
    pins: dict[str, dict[str, list[str]]] = {}
    for c in claims:
        if c["kind"] in ("pin", "runtime-default"):
            pins.setdefault(c["name"], {}).setdefault(c["version"], []).append(
                f"{c['file']}:{c['line']}")
    for name, versions in sorted(pins.items()):
        if len(versions) < 2:
            continue
        files_per_version = {v: {loc.rsplit(":", 1)[0] for loc in locs}
                             for v, locs in versions.items()}
        # A single file quoting several historical versions of the same tool is
        # a release note, not a contradiction between files.
        locs = [loc for v_locs in versions.values() for loc in v_locs]
        files = {f for f in files_per_version.values() for f in f}
        if len(files) < 2:
            continue
        detail = "; ".join(f"{name} {v} at {locs[0]}" for v, locs in sorted(versions.items()))
        problems.append({
            "kind": "contradiction",
            "file": locs[0],
            "reason": f"pinned {name!r} contradicts itself across files: {detail}"})
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    claims, marked = collect_claims(args.skills_dir)
    problems = check(args.skills_dir, claims)
    files = list(iter_files(args.skills_dir))
    by_kind: dict[str, int] = {}
    for c in claims:
        by_kind[c["kind"]] = by_kind.get(c["kind"], 0) + 1

    if args.json:
        print(json.dumps(problems, indent=2))
        for m in marked:
            print(f"(allow) {m} carries the '{ALLOW_MARKER}' marker", file=sys.stderr)
    else:
        for p in problems:
            print(f"  x [{p['kind']}] {p['file']}: {p['reason']}")
        for m in marked:
            print(f"  (allow) {m} carries the '{ALLOW_MARKER}' marker")
        kinds = ", ".join(f"{n} {k}" for k, n in sorted(by_kind.items())) or "none"
        print(f"\n{len(files)} files scanned, {len(claims)} version claims ({kinds}), "
              f"{len(marked)} allow-marked line(s), {len(problems)} violation(s) found.")

    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
