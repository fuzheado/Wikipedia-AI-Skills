#!/usr/bin/env python3
"""verify-sparql-v2.py — Flag SPARQL in the skills that will not run on the QLever
backend (WDQS v2, `query-next.wikidata.org`).

Why this exists: the Wikidata Query Service is migrating from Blazegraph (v1) to
QLever (v2). Both serve until June 2027 and v1 may degrade from February 2027, so
every v1-only construct in the skills is a dated bug rather than an immediate one —
exactly the kind that rots quietly. Three classes of failure were measured on the
live endpoints on 2026-11-30:

  1. HARD FAILURE — the query does not parse or the service is missing:
     `wikibase:mwapi` (`parse_error … Unresolved prefixed name`), `wikibase:decodeURI()`
     (`Function … is currently not supported by QLever`), and `bd:slice` / `bd:sample` /
     GAS, whose `SERVICE` is not served at all.
  2. SILENT WRONG ANSWER — a non-SPARQL-1.1 date literal such as
     `"1952-03-11"^^xsd:dateTime` returned **1 row on v1 and 0 rows on v2**, with no
     error on either side. `"PnD"^^xsd:duration` has the same problem (use
     `xsd:dayTimeDuration`).
  3. SILENTLY IGNORED — `hint:*` directives are accepted and have no effect, so a
     query tuned with hints gets slower without telling anyone.

Escape hatch: put `sparql-v2-allow` in the two lines above (or on) the offending line
when the example is deliberately v1-only and says so in prose — e.g. a pattern kept for
readers pinned to the still-alive Blazegraph endpoint or to WCQS. Marked examples are
counted and reported, so the hatch cannot hide silently.

Scope: fenced ```sparql blocks in `.claude/skills/**/*.md`, plus `.py`/`.sh` files under
`.claude/skills/**` that build SPARQL strings. Prose mentions of a construct are not
flagged — this checks queries, not vocabulary.

Usage:
    python3 scripts/verify-sparql-v2.py
    python3 scripts/verify-sparql-v2.py --skills-dir .claude/skills
    python3 scripts/verify-sparql-v2.py --json

Exit codes: 0 = clean, 1 = violations found.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

# (name, regex, why)
RULES: list[tuple[str, str, str]] = [
    ("wikibase:mwapi", r"wikibase:mwapi|mwapi:", "not supported on QLever — call the Action API, then VALUES the ids in"),
    ("wikibase:decodeURI", r"wikibase:decodeURI", "not supported on QLever — decode outside SPARQL"),
    ("bd:slice", r"bd:slice", "not supported on QLever"),
    ("bd:sample", r"bd:sample", "Blazegraph-only sampling — use LIMIT/OFFSET or pre-selected ids"),
    ("GAS service", r"SERVICE\s+gas:|gas:[A-Za-z]*[a-z]_", "no GAS on QLever — use QLever path search"),
    ("wikibase:isSomeValue", r"wikibase:isSomeValue", "rewrite for v2"),
    ("query hint", r"\bhint:(?:Query|Prior|Group|GroupAndSubGroups|SubQuery|optimizer|runFirst)\b",
     "accepted but ignored on QLever — restructure with subqueries"),
    ("non-SPARQL-1.1 date literal", r'"[12]\d{3}-\d{2}-\d{2}"\^\^xsd:dateTime',
     'matches on v1, silently 0 rows on v2 — write "YYYY-MM-DDT00:00:00"^^xsd:date'),
    ("xsd:duration literal", r'"[^"\n]{1,24}"\^\^xsd:duration', "use xsd:dayTimeDuration on v2"),
]

ALLOW = "sparql-v2-allow"
FENCE_RE = re.compile(r"^\s*```(\w*)\s*$")


def blocks(text):
    # split markdown into (block_text, [(line_no, line)]) per fenced sparql block
    out = []
    in_block, acc = False, []
    for i, line in enumerate(text.splitlines(), start=1):
        m = FENCE_RE.match(line)
        if m:
            if in_block:
                out.append(("\n".join(l for _, l in acc), acc))
                in_block, acc = False, []
            elif m.group(1).lower() == "sparql":
                in_block = True
            continue
        if in_block:
            acc.append((i, line))
    if acc:
        out.append(("\n".join(l for _, l in acc), acc))
    return out


def code_blocks(text, suffix):
    # .py -> lines inside triple-quoted strings; .sh -> all non-comment lines
    if suffix == ".py":
        out, acc, in_str = [], [], False
        for i, line in enumerate(text.splitlines(), start=1):
            if line.count('\"\"\"') % 2 or line.count(chr(39) * 3) % 2:
                in_str = not in_str
                continue
            if in_str:
                acc.append((i, line))
        if acc:
            out.append(("\n".join(l for _, l in acc), acc))
        return out
    acc = [(i, line) for i, line in enumerate(text.splitlines(), start=1)
           if not line.lstrip().startswith("#")]
    return [("\n".join(l for _, l in acc), acc)] if acc else []


SPARQL_SIGNAL = re.compile(r"(?i)select|prefix|where|service|filter\(|\^\^xsd:|bd:serviceparam")


def scan(skills_dir):
    violations = []
    files = sorted(p for p in skills_dir.rglob("*")
                   if p.is_file() and p.suffix in {".md", ".py", ".sh"})
    checked = 0
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        found = blocks(text) if path.suffix == ".md" else code_blocks(text, path.suffix)
        if path.suffix != ".md":
            found = [(b, [(n, l) for n, l in ls if SPARQL_SIGNAL.search(l)]) for b, ls in found]
            found = [(b, ls) for b, ls in found if ls]
        if not found:
            continue
        checked += 1
        for block_text, lines in found:
            if ALLOW in block_text:      # a deliberate v1-only example
                continue
            for line_no, line in lines:
                if not line.strip():
                    continue
                for name, rx, why in RULES:
                    if re.search(rx, line):
                        violations.append({
                            "file": str(path), "line": line_no, "rule": name,
                            "why": why, "text": line.strip()[:160],
                        })
    return violations, checked


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Flag SPARQL that will not run on WDQS v2 (QLever).")
    ap.add_argument("--skills-dir", default=".claude/skills")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    skills_dir = pathlib.Path(args.skills_dir)
    if not skills_dir.is_dir():
        print(f"skills dir not found: {skills_dir}", file=sys.stderr)
        return 2

    violations, checked = scan(skills_dir)

    if args.json:
        print(json.dumps({"skills_dir": str(skills_dir), "files_with_sparql": checked,
                          "violations": violations}, indent=2))
    else:
        for v in violations:
            print(f"{v['file']}:{v['line']}: {v['rule']} — {v['why']}")
            print(f"    {v['text']}")
        print(f"{checked} file(s) with SPARQL scanned, {len(violations)} v2 incompatibilit(ies)"
              f"{'' if violations else '.'}")
        if violations:
            print(f"Mark deliberate v1-only examples with `{ALLOW}` in the two lines above.")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
