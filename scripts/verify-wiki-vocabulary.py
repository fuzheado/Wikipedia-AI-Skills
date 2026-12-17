#!/usr/bin/env python3
"""verify-wiki-vocabulary.py — Check MediaWiki vocabulary cited in the skills
against the ground-truth snapshot (scripts/wiki-vocabulary.json).

Catches the "invented vocabulary" class that the other verifiers do not see:

  1. LANGUAGE CODES — every code in a single- or double-quoted SPARQL
     `wikibase:language "…"` / `'…'` list must be a language the wiki supports
     (templated tokens such as `[AUTO_LANGUAGE]`, `%s`, `{user_lang}` are
     skipped). Codes in URL/query parameters (`uselang=`, `setlang=`,
     `languages=`) and `Accept-Language` headers are checked too.
  2. NAMESPACE IDS — `page_namespace = N`, `lt_namespace = N`, `namespace N`,
     and `ns=N` must be real namespace ids for the site. Ids up to five digits
     are matched so real 3–4 digit namespaces (710, 828, 1728/1729 …) are
     checked as well as 4-digit invented ones.

All `.md`, `.py`, and `.sh` files under the skills directory are scanned.
Offline: the snapshot comes from siteinfo (scripts/refresh-wiki-vocabulary.py).

Usage:
    python3 scripts/verify-wiki-vocabulary.py
    python3 scripts/verify-wiki-vocabulary.py --json
    python3 scripts/verify-wiki-vocabulary.py --skills-dir .claude/skills
    python3 scripts/verify-wiki-vocabulary.py --max-age-days 0

Exit codes: 0 = clean, 1 = violations found.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"
DEFAULT_SNAPSHOT = SCRIPT_DIR / "wiki-vocabulary.json"

LANG_LIST_RE = re.compile(r"""wikibase:language\s+(["'])([^"']+)\1""")
# Query-string form: ?uselang=en, &setlang=fr, &languages=en|mul (URL only, so
# Python/SQL variables such as `languages=request_langs` are not mistaken for codes)
PARAM_LANG_RE = re.compile(
    r"""[?&](?:uselang|setlang|languages)\s*=\s*["']?([^\s&#"'`<>)]+)"""
)
# Dict / keyword-argument form: {"languages": "en|mul"}, languages='en'
PARAM_QUOTED_RE = re.compile(
    r"""(?<![A-Za-z0-9_])(?:uselang|setlang|languages)["']?\s*[:=]\s*["']([^"']+)["']"""
)
# Accept-Language header (quoted or unquoted): Accept-Language: en-US,en;q=0.9
HEADER_LANG_RE = re.compile(
    r"""Accept-Language["']?\s*[:=]\s*["']?([^"'\n}]+)"""
)
NAMESPACE_RE = re.compile(
    r"""(?:\b(?:page_namespace|lt_namespace|namespace)\s*[= ]\s*(-?\d{1,5})\b"""
    r"""|\bns\s*=\s*(-?\d{1,5})\b)"""
)
TEMPLATED_RE = re.compile(r"[\[\]{}%<>$]")
SCAN_SUFFIXES = {".md", ".py", ".sh"}
SKIP_DIR_NAMES = {"__pycache__", ".git", "node_modules"}


def load_snapshot(path: Path) -> dict:
    return json.loads(path.read_text())


def _code_ok(code: str, languages: set[str], header: bool = False) -> bool:
    if code in languages:
        return True
    # Accept-Language tags may carry a BCP 47 region/script suffix (fr-CH);
    # accept them when the base MediaWiki language code is known.
    if header and "-" in code:
        base = code.split("-", 1)[0]
        if base in languages:
            return True
    return False


def _split_param_codes(value: str, header: bool = False) -> list[str]:
    value = value.replace("\\|", "|")
    if header:
        parts = []
        for piece in value.split(","):
            tag = piece.split(";", 1)[0].strip()
            if tag and tag != "*":
                parts.append(tag)
        return parts
    return [tok.strip() for tok in re.split(r"[,\s|]+", value.strip()) if tok.strip()]


def scan_file(path: Path, snapshot: dict) -> list[dict]:
    languages = set(snapshot.get("languages", []))
    namespaces = set(snapshot.get("namespaces", {}))
    problems: list[dict] = []
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return problems
    for i, raw_line in enumerate(text.splitlines(), 1):
        line = unquote(raw_line)

        def check_codes(codes, header=False):
            for code in codes:
                if not code or TEMPLATED_RE.search(code):
                    continue
                # Only code-shaped tokens are language codes; punctuation/expressions
                # captured from code or URLs (variables, calls) are not codes.
                if not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*", code):
                    continue
                if not _code_ok(code, languages, header=header):
                    problems.append({"file": str(path), "line": i, "term": code,
                                     "reason": "unknown language code"})

        for m in LANG_LIST_RE.finditer(line):
            check_codes(re.split(r"[,\s]+", m.group(2).strip()))
        for pattern in (PARAM_QUOTED_RE, PARAM_LANG_RE):
            for value in pattern.findall(line):
                check_codes(_split_param_codes(value))
        for value in HEADER_LANG_RE.findall(line):
            check_codes(_split_param_codes(value, header=True), header=True)

        for m in NAMESPACE_RE.finditer(line):
            ns = m.group(1) if m.group(1) is not None else m.group(2)
            if ns not in namespaces:
                problems.append({"file": str(path), "line": i, "term": ns,
                                 "reason": "unknown namespace id"})
    return problems


def _iter_files(skills_dir: Path):
    for path in sorted(skills_dir.rglob("*")):
        if not path.is_file() or path.suffix not in SCAN_SUFFIXES:
            continue
        if any(part in SKIP_DIR_NAMES for part in path.parts):
            continue
        yield path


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

    files = list(_iter_files(args.skills_dir))
    problems: list[dict] = []
    for path in files:
        problems.extend(scan_file(path, snapshot))

    if args.json:
        print(json.dumps(problems, indent=2))
    else:
        for p in problems:
            print(f"  x {p['file']}:{p['line']}  {p['term']}  ({p['reason']})")
        print(f"\n{len(files)} skill files scanned, {len(problems)} vocabulary violation(s).")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
