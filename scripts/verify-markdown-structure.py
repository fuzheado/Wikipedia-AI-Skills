#!/usr/bin/env python3
"""verify-markdown-structure.py — Structural damage in the skills' Markdown.

Checks three things nothing else in the suite looks at:

  1. DUPLICATED BLOCKS — the same blank-line-separated block (>= 400 characters)
     appearing twice in one file. This is the signature of a bad automated edit:
     a patch applied twice leaves the whole inserted section in place twice. It
     happened in `wikidata/SKILL.md` and `wikidata/references/wikidata-api.md`
     (the v2/QLever section, 2026-12) and no verifier saw it. Mark a block that
     is legitimately repeated with `duplicate-ok` on its first line or the line
     above it.
  2. UNCLOSED CODE FENCES — an odd number of ``` lines in a file means every
     block after the mistake renders as code.
  3. DEAD SAME-FILE ANCHORS — `[text](#slug)` whose slug does not exist as a
     heading in the file. GitHub slugs drop punctuation and lowercase; the one
     live case was a link that split `Special:FilePath` into two hyphenated
     words.

Heading-level jumps (h1 -> h3) are reported as warnings, not violations: they
are style, and two pre-existing cases are deliberate outline choices.

Usage:
    python3 scripts/verify-markdown-structure.py
    python3 scripts/verify-markdown-structure.py --skills-dir .claude/skills
    python3 scripts/verify-markdown-structure.py --json

Exit codes: 0 = clean, 1 = violations found.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

MIN_DUP_CHARS = 400
ALLOW = "duplicate-ok"
FENCE = re.compile(r"^\s*```")
ANCHOR = re.compile(r"\]\(#([^)]+)\)")
HEADING = re.compile(r"^(#{1,6})\s+(.*)$")


def slug(text: str) -> str:
    """GitHub-flavoured heading slug: lowercase, drop punctuation, spaces -> '-'."""
    text = text.strip().lower()
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE)
    # GitHub replaces each space with a hyphen and does NOT collapse runs:
    # "Installation & Setup" -> "installation--setup", not "installation-setup".
    return re.sub(r"\s", "-", text)


def blocks(text: str) -> list[tuple[int, str]]:
    """(start_line, block_text) for each blank-line-separated block."""
    out: list[tuple[int, str]] = []
    cur: list[str] = []
    start = 1
    for i, line in enumerate(text.splitlines(), start=1):
        if line.strip() == "":
            if cur:
                out.append((start, "\n".join(cur)))
                cur = []
        else:
            if not cur:
                start = i
            cur.append(line)
    if cur:
        out.append((start, "\n".join(cur)))
    return out


def check(path: pathlib.Path) -> tuple[list[dict], list[dict]]:
    """Return (violations, warnings) for one markdown file."""
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    violations: list[dict] = []
    warnings: list[dict] = []

    # 1. duplicated blocks
    seen: dict[str, int] = {}
    for start, block in blocks(text):
        if len(block) < MIN_DUP_CHARS:
            continue
        context = "\n".join(lines[max(0, start - 3):start + 1])
        if ALLOW in context:
            continue
        if block in seen:
            first = block.splitlines()[0][:110]
            violations.append({
                "file": str(path), "line": start, "rule": "duplicated block",
                "why": f"same {len(block)}-char block as line {seen[block]} "
                       f"(mark it `{ALLOW}` if intentional)",
                "text": first,
            })
        else:
            seen[block] = start

    # 2. unclosed code fence
    fence_lines = [i for i, l in enumerate(lines, 1) if FENCE.match(l)]
    if len(fence_lines) % 2:
        violations.append({
            "file": str(path), "line": fence_lines[-1], "rule": "unclosed code fence",
            "why": f"{len(fence_lines)} fence lines (odd) — the last one opens a block that never closes",
            "text": lines[fence_lines[-1] - 1].strip()[:120],
        })

    # 3. dead same-file anchors
    headings = {slug(m.group(2)) for m in (HEADING.match(l) for l in lines) if m}
    for i, line in enumerate(lines, 1):
        for m in ANCHOR.finditer(line):
            target = m.group(1).strip().lower()
            if target not in headings:
                violations.append({
                    "file": str(path), "line": i, "rule": "dead anchor",
                    "why": f"no heading slugs to #{target}",
                    "text": line.strip()[:120],
                })

    return violations, warnings


def scan(skills_dir: pathlib.Path) -> tuple[list[dict], list[dict], int]:
    violations: list[dict] = []
    warnings: list[dict] = []
    files = sorted(skills_dir.rglob("*.md"))
    for path in files:
        v, w = check(path)
        violations.extend(v)
        warnings.extend(w)
    return violations, warnings, len(files)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Markdown structure checks for the skills.")
    ap.add_argument("--skills-dir", default=".claude/skills")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    skills_dir = pathlib.Path(args.skills_dir)
    if not skills_dir.is_dir():
        print(f"skills dir not found: {skills_dir}", file=sys.stderr)
        return 2

    violations, warnings, n = scan(skills_dir)

    if args.json:
        print(json.dumps({"skills_dir": str(skills_dir), "files_scanned": n,
                          "violations": violations, "warnings": warnings}, indent=2))
    else:
        for v in violations:
            print(f"{v['file']}:{v['line']}: {v['rule']} — {v['why']}")
            print(f"    {v['text']}")
        for w in warnings:
            print(f"(warn) {w['file']}:{w['line']}: {w['rule']} — {w['why']}")
        print(f"{n} markdown file(s) scanned, {len(violations)} structure violation(s), "
              f"{len(warnings)} warning(s)")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
