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
     `"1952-03-11"^^xsd:dateTime` (also single-quoted, or with the full
     `^^<http://www.w3.org/2001/XMLSchema#dateTime>` datatype IRI) returned
     **1 row on v1 and 0 rows on v2**, with no error on either side.
     `"PnD"^^xsd:duration` has the same problem (use `xsd:dayTimeDuration`).
  3. SILENTLY IGNORED — `hint:*` directives are accepted and have no effect, so a
     query tuned with hints gets slower without telling anyone.

Escape hatch: put `sparql-v2-allow` on the offending line or in the two lines above
it. The marker applies per query: one marked query in a block does not excuse the
next query in the same block. Use it when the example is deliberately v1-only and
says so in prose — e.g. a pattern kept for readers pinned to the still-alive
Blazegraph endpoint or to WCQS. Marked examples are counted and reported, so the
hatch cannot hide silently.

Scope: fenced ```sparql blocks and inline-code SPARQL in `.claude/skills/**/*.md`,
plus `.py`/`.sh` files under `.claude/skills/**` that build SPARQL strings
(URL-encoded shell lines are decoded first) and `.rq`/`.sparql` query files. Prose
mentions of a construct are not flagged — this checks queries, not vocabulary.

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
from urllib.parse import unquote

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
    ("non-SPARQL-1.1 date literal",
     r"""(["'])[12]\d{3}-\d{2}-\d{2}\1\s*\^\^\s*(?:xsd:dateTime|<https?://www\.w3\.org/2001/XMLSchema#dateTime>)""",
     'matches on v1, silently 0 rows on v2 — write "YYYY-MM-DDT00:00:00"^^xsd:date'),
    ("xsd:duration literal",
     r"""(["'])[^"'\n]{1,24}\1\s*\^\^\s*(?:xsd:duration|<https?://www\.w3\.org/2001/XMLSchema#duration>)""",
     "use xsd:dayTimeDuration on v2"),
]

ALLOW = "sparql-v2-allow"
FENCE_RE = re.compile(r"^\s*```(\w*)\s*$")
QUERY_START_RE = re.compile(r"^\s*(?:PREFIX|BASE|SELECT|ASK|CONSTRUCT|DESCRIBE)\b", re.I)
QUERY_BODY_RE = re.compile(r"^\s*(?:SELECT|ASK|CONSTRUCT|DESCRIBE)\b", re.I)
INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
SPARQL_SIGNAL = re.compile(
    r"(?i)\b(?:select|prefix|where|service)\b|filter\(|\^\^|bd:serviceparam"
)
SUFFIXES = {".md", ".py", ".sh", ".rq", ".sparql"}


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


def inline_spans(text):
    """Inline code spans in prose (lines outside fenced blocks)."""
    spans = []
    in_block = False
    for i, line in enumerate(text.splitlines(), start=1):
        if FENCE_RE.match(line):
            in_block = not in_block
            continue
        if in_block:
            continue
        for m in INLINE_CODE_RE.finditer(line):
            span = m.group(1)
            if SPARQL_SIGNAL.search(span):
                spans.append((i, span))
    return spans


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
    if suffix in (".rq", ".sparql"):
        acc = [(i, line) for i, line in enumerate(text.splitlines(), start=1)
               if not line.lstrip().startswith("#")]
        return [("\n".join(l for _, l in acc), acc)] if acc else []
    acc = [(i, line) for i, line in enumerate(text.splitlines(), start=1)
           if not line.lstrip().startswith("#")]
    return [("\n".join(l for _, l in acc), acc)] if acc else []


def split_queries(lines):
    """Group lines into query-sized chunks (blank line or top-level query start)."""
    chunks, cur = [], []
    base_indent = None
    has_query = False
    for item in lines:
        _, line = item
        if not line.strip():
            if cur:
                chunks.append(cur)
                cur, base_indent, has_query = [], None, False
            continue
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if cur and QUERY_START_RE.match(line) and has_query and indent <= (base_indent or 0):
            chunks.append(cur)
            cur, base_indent, has_query = [], None, False
        if not cur:
            base_indent = indent
        cur.append(item)
        if QUERY_BODY_RE.match(line):
            has_query = True
    if cur:
        chunks.append(cur)
    return chunks


def _allowed(chunk, source_lines, extra_start=None):
    if any(ALLOW in line for _, line in chunk):
        return True
    # Inline-code chunks hold only the code span, so also check the full source
    # line the chunk came from (the marker may sit beside the span on that line).
    for line_no, _ in chunk:
        if 0 <= line_no - 1 < len(source_lines) and ALLOW in source_lines[line_no - 1]:
            return True
    starts = [chunk[0][0]] if chunk else []
    if extra_start is not None:
        starts.append(extra_start)
    for start in starts:
        for back in (1, 2):
            idx = start - 1 - back
            if 0 <= idx < len(source_lines) and ALLOW in source_lines[idx]:
                return True
    return False


def _check_chunk(chunk, source_lines, violations, path, allow_marked=None):
    found = []
    for line_no, line in chunk:
        if not line.strip():
            continue
        for name, rx, why in RULES:
            if re.search(rx, line):
                found.append({
                    "file": str(path), "line": line_no, "rule": name,
                    "why": why, "text": line.strip()[:160],
                })
    if not found:
        return
    if _allowed(chunk, source_lines):
        if allow_marked is not None:
            allow_marked.append(f"{path}:{chunk[0][0]}")
        return
    violations.extend(found)


def scan(skills_dir, stats=None):
    violations = []
    allow_marked = []
    files = sorted(p for p in skills_dir.rglob("*")
                   if p.is_file() and p.suffix in SUFFIXES
                   and not any(part in {"__pycache__", ".git", "node_modules"}
                               for part in p.parts))
    checked = 0
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        source_lines = text.splitlines()
        found = []
        if path.suffix == ".md":
            found = blocks(text)
            inline = inline_spans(text)
        else:
            found = code_blocks(text, path.suffix)
            inline = []
            if path.suffix in (".py", ".sh"):
                filtered = []
                for block_text, lines in found:
                    kept = []
                    for n, l in lines:
                        probe = unquote(l) if path.suffix == ".sh" else l
                        if SPARQL_SIGNAL.search(probe):
                            kept.append((n, probe))
                    if kept:
                        filtered.append(("\n".join(l for _, l in kept), kept))
                found = filtered
        if not found and not inline:
            continue
        checked += 1
        for block_text, lines in found:
            for chunk in split_queries(lines):
                _check_chunk(chunk, source_lines, violations, path, allow_marked)
        for line_no, span in inline:
            _check_chunk([(line_no, span)], source_lines, violations, path, allow_marked)
    if stats is not None:
        stats["allow_marked"] = allow_marked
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

    stats: dict = {}
    violations, checked = scan(skills_dir, stats=stats)
    marked = stats.get("allow_marked", [])

    if args.json:
        print(json.dumps({"skills_dir": str(skills_dir), "files_with_sparql": checked,
                          "violations": violations,
                          "allow_marked": marked, "allow_marked_count": len(marked)},
                         indent=2))
    else:
        for v in violations:
            print(f"{v['file']}:{v['line']}: {v['rule']} — {v['why']}")
            print(f"    {v['text']}")
        print(f"{checked} file(s) with SPARQL scanned, {len(violations)} v2 incompatibilit(ies), "
              f"{len(marked)} allow-marked query(ies){'' if violations else '.'}")
        if violations:
            print(f"Mark deliberate v1-only examples with `{ALLOW}` on or above the offending query.")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
