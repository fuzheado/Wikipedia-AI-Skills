#!/usr/bin/env python3
"""verify-mul-labels.py — Enforce the `mul` (multiple languages) default-value rule.

Wikidata stores language-independent labels and aliases as *default values*
under the language code `mul` ("multiple languages") — see
https://www.wikidata.org/wiki/Help:Default_values_for_labels_and_aliases.
A label request that asks for a reader language plus `en` does **not** receive
them, and the failure is silent: the caller renders the bare QID ("Q7186")
where a reader expects "Marie Curie". Documented in the wikidata skill
("Getting Labels: `mul` Is Not Optional", measured 2026-09-14).

Three offline checks (no network):

  1. SPARQL label service — every `wikibase:language "..."` (or `'...'`) list
     must contain `mul`. The label service does not fall back to defaults on
     its own: a query with only "en" returns the QID as the label.
  2. Label-fetching scripts — every shipped `.py`/`.sh` file that fetches
     labels, aliases, or descriptions (content trigger: `wbgetentities` or a
     `props=`/`"props":` list naming labels/aliases/descriptions) must
     reference `mul`, `languagefallback`, or `resolve_fallback()` (the three
     ways to resolve defaults), so no reader silently reads a single language
     and prints "(no label)" for a mul-only entity. This replaces a pinned
     list of paths, so new readers are covered automatically.
  3. Language-filter requests — a piped `languages=` value (dict form
     `"languages": "en|fr"` or URL form `&languages=en|fr`, also when
     percent-encoded as `%7C`), a single-language label request such as
     `wbgetentities&props=labels&languages=en`, or a JSON/Python list form
     `{"languages": ["en", "fr"]}` must contain `mul` (or use
     `languagefallback=1`). A request that omits defaults is incomplete.

Escape hatch: append the marker `verify-mul-labels: allow` to a line that
deliberately shows the wrong form (e.g. the negative example in the wikidata
skill's comparison table). Marked lines are counted and reported, so the
escape hatch cannot hide silently.

Usage:
    python3 scripts/verify-mul-labels.py
    python3 scripts/verify-mul-labels.py --skills-dir .claude/skills
    python3 scripts/verify-mul-labels.py --json

Exit codes: 0 = clean, 1 = violations found.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"

ALLOW_MARKER = "verify-mul-labels: allow"

# Kept for backwards compatibility with callers/tests that referenced the old
# pinned-path whitelist. Rule 2 is now driven by a content trigger instead.
LABEL_READERS: dict[str, str] = {}
MUL_TOKENS = ("mul", "languagefallback", "resolve_fallback")

SERVICE_RE = re.compile(r"""wikibase:language\s*(["'])([^"']+)\1""")
# "languages": "en|fr", languages='en|fr', languages=en|fr (inside a mapping/params dict)
PIPED_DICT_RE = re.compile(r"""(?<![A-Za-z0-9_])languages["']?\s*[:=]\s*["']([^"']*\|[^"']*)["']""")
# ...?languages=en|fr and ...&languages=en|fr (query-string form)
PIPED_URL_RE = re.compile(r"""[?&]languages=([^\s"'&#]*\|[^\s"'&#]*)""")
# Single-language parameter forms. These only count as label requests when a
# nearby line shows a label fetch (so a catalogue's `?languages=en` is ignored).
SINGLE_QUOTED_RE = re.compile(r"""(?<![A-Za-z0-9_])languages["']?\s*[:=]\s*["']([^"']+)["']""")
SINGLE_URL_RE = re.compile(r"""[?&]languages=([^\s"'&#`<>)]+)""")
# JSON/Python list or tuple form: {"languages": ["en", "fr"]}, languages=("en","de")
LIST_LANGS_RE = re.compile(
    r"""(?<![A-Za-z0-9_])languages["']?\s*[:=]\s*([\[(])([^\])]*)[\])]"""
)
LABEL_CONTEXT_RE = re.compile(
    r"""\bwbgetentities\b|\bwblgetentities\b|\bget_labels\b|\bfetch_labels\b"""
    r"""|props\s*[=:]\s*["']?[^"'\n]*\b(?:labels|aliases|descriptions)\b"""
    r"""|["']props["']\s*:\s*["'][^"']*\b(?:labels|aliases|descriptions)\b""",
    re.I,
)
# Content trigger replacing the old pinned-path whitelist.
LABEL_FETCH_RE = re.compile(
    r"""\bwbgetentities\b|\bwblgetentities\b"""
    r"""|props\s*[=:]\s*["']?[^"'\n]*\b(?:labels|aliases|descriptions)\b"""
    r"""|["']props["']\s*:\s*["'][^"']*\b(?:labels|aliases|descriptions)\b""",
    re.I,
)

SCAN_SUFFIXES = {".md", ".py", ".sh", ".json"}
SCRIPT_SUFFIXES = {".py", ".sh"}
SKIP_DIR_NAMES = {"__pycache__", ".git", "node_modules"}


def _iter_files(skills_dir: Path, suffixes=SCAN_SUFFIXES):
    for path in sorted(skills_dir.rglob("*")):
        if not path.is_file() or path.suffix not in suffixes:
            continue
        if any(part in SKIP_DIR_NAMES for part in path.parts):
            continue
        yield path


def _split_mul(raw: str):
    r"""Return tokens for a piped/space/comma language list.

    Normalizes markdown escapes and quoting: the skills write the same value
    as `languages=en\|mul` (table cell), "en|mul" (JSON), `{lang}|mul|en`
    (template).
    """
    cleaned = raw.replace("\\|", "|").replace("`", "").replace('"', "").replace("'", "")
    return [tok.strip() for tok in re.split(r"[|,]", cleaned) if tok.strip()]


def _has_fallback(decoded_line: str) -> bool:
    return "languagefallback" in decoded_line


def _has_label_context(raw_lines: list[str], idx: int, radius: int = 4) -> bool:
    lo = max(0, idx - radius)
    hi = min(len(raw_lines), idx + radius + 1)
    return any(LABEL_CONTEXT_RE.search(unquote(l)) for l in raw_lines[lo:hi])


def scan_file(path: Path, skills_dir: Path) -> tuple[list[str], list[str]]:
    """Return (violations, allow_marked) for one skill file."""
    rel = path.relative_to(skills_dir)
    violations: list[str] = []
    allow_marked: list[str] = []

    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return violations, allow_marked

    raw_lines = text.splitlines()
    for lineno, line in enumerate(raw_lines, start=1):
        decoded = unquote(line)  # URL-encoded SPARQL / params in shell scripts
        marker = ALLOW_MARKER in line
        if marker:
            allow_marked.append(f"{rel}:{lineno}")

        for m in SERVICE_RE.finditer(decoded):
            raw = m.group(2)
            tokens = _split_mul(raw)
            if "mul" in tokens:
                continue
            if marker:
                continue
            violations.append(
                f"{rel}:{lineno}: SPARQL label service without mul — "
                f'wikibase:language "{raw}" renders QIDs for mul-only items; '
                f'use "[AUTO_LANGUAGE],mul,en"'
            )

        for pattern in (PIPED_DICT_RE, PIPED_URL_RE):
            for raw in pattern.findall(decoded):
                # Skip code like `"|".join(langs)` — a separator literal, not a list.
                if not any(ch.isalnum() for ch in raw):
                    continue
                tokens = _split_mul(raw)
                if "mul" in tokens or marker:
                    continue
                violations.append(
                    f"{rel}:{lineno}: multi-language label request without mul — "
                    f'languages="{raw}" drops default values; add mul '
                    f'(or use languagefallback=1)'
                )

        # Single-language label request (`languages=en`) — only when this line
        # (or a nearby line) is visibly fetching labels/aliases/descriptions.
        if _has_label_context(raw_lines, lineno - 1) and not _has_fallback(decoded):
            for pattern in (SINGLE_QUOTED_RE, SINGLE_URL_RE):
                for raw in pattern.findall(decoded):
                    if not raw or _has_fallback(raw):
                        continue
                    tokens = _split_mul(raw)
                    if not tokens or "mul" in tokens:
                        continue
                    if any(ch in raw for ch in "[](){}"):
                        continue  # list/expression form handled separately
                    if marker:
                        continue
                    violations.append(
                        f"{rel}:{lineno}: single-language label request without mul — "
                        f'languages="{raw}" drops default values; add mul '
                        f'(or use languagefallback=1)'
                    )

        # JSON/Python list or tuple form: {"languages": ["en", "fr"]}
        for opener, raw_list in LIST_LANGS_RE.findall(decoded):
            if not raw_list.strip():
                continue
            codes = re.findall(r"""["']([^"']+)["']""", raw_list)
            if not codes:
                continue
            if "mul" in {c.strip() for c in codes} or marker:
                continue
            # A bracket list is the explicit JSON/Python `languages` field; tuple
            # forms are only label requests when the surrounding line says so.
            if opener == "(" and not _has_label_context(raw_lines, lineno - 1):
                continue
            violations.append(
                f"{rel}:{lineno}: multi-language label request without mul — "
                f'languages=[{"...".join(codes)}] drops default values; add mul '
                f'(or use languagefallback=1)'
            )

    return violations, allow_marked


def scan_label_readers(skills_dir: Path) -> list[str]:
    """Rule 2: any script fetching labels must resolve default values.

    The trigger is the file's content (`wbgetentities` or a `props=` list that
    names labels/aliases/descriptions), not a pinned path list, so a newly
    added reader is covered without editing this verifier.
    """
    problems: list[str] = []
    for path in _iter_files(skills_dir, SCRIPT_SUFFIXES):
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if not LABEL_FETCH_RE.search(text):
            continue
        if any(token in text for token in MUL_TOKENS):
            continue
        rel = path.relative_to(skills_dir)
        problems.append(
            f"{rel}: label-fetching script references none of {MUL_TOKENS} — "
            f"it will report mul-only entities as label-less "
            f"(add `<lang>|mul` + a mul fallback, languagefallback=1, or "
            f"resolve_fallback())"
        )
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR,
                    help="skills directory to scan (default: .claude/skills)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    if not args.skills_dir.is_dir():
        print(f"error: no such skills directory: {args.skills_dir}", file=sys.stderr)
        return 1

    files = list(_iter_files(args.skills_dir))
    problems: list[str] = []
    marked: list[str] = []
    for path in files:
        file_problems, file_marked = scan_file(path, args.skills_dir)
        problems.extend(file_problems)
        marked.extend(file_marked)
    problems.extend(scan_label_readers(args.skills_dir))

    if args.json:
        print(json.dumps({"violations": problems, "count": len(problems),
                          "allow_marked": marked, "files_scanned": len(files)},
                         indent=2))
    else:
        for p in problems:
            print(f"  x {p}")
        for m in marked:
            print(f"  (allow) {m} carries the '{ALLOW_MARKER}' marker")
        print(f"\n{len(files)} files scanned, {len(problems)} mul default-value "
              f"violation(s), {len(marked)} allow-marked line(s).")

    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
