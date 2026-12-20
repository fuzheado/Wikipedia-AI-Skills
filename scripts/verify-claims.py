#!/usr/bin/env python3
"""verify-claims.py — Check hard numeric claims in the skill corpus against the
numeric-claim ledger (scripts/claim-ledger.json).

Catches the "confidently wrong constant" class: a skill stating a rate limit,
quota, threshold or context window that disagrees with the documented value
for the same topic:

  * gateway rate-limit classes (10 / 200 / 2000 req/min) and the invented
    "200 req/s burst, 50 req/s sustained" Action API figures
  * Lift Wing external-usage limits (15 / 100 req/s) and the LiftWingLLM
    100 req/hour public budget
  * context windows (llm-qwen38-27b 262,144 tokens, llm-qwen36-27b 32,768)
  * English Wikipedia autoconfirmed threshold (4 days, 10 edits)
  * maximum thumbnail width accepted by iiurlwidth (3,840 px)
  * WDQS 60 s query timeout, srlimit maxima, titles= batch limit

Each ledger entry records {topic, canonical_value, unit, source_url,
checked_at, aliases, patterns, verification}. 'verification' says whether the
value was fetched live from the source on checked_at ('live') or only read
from the cited document ('read-only'). 'patterns' are regexes with named
groups `value` (required) and `unit` (optional); a number matched by a
pattern is converted to the entry's unit (req/s <-> req/min <-> req/h, or a
trailing K suffix on token counts) and compared with canonical_value.

Escape hatch: a line that deliberately states a different-but-valid value
must carry an explicit, counted marker with a reason, e.g.

    ... value ... <!-- claim: allow - historical value, superseded 2026-11-27 -->

A marker without a reason is itself a violation. Markers are counted in the
summary line so drift cannot hide behind them.

Usage:
    python3 scripts/verify-claims.py
    python3 scripts/verify-claims.py --json
    python3 scripts/verify-claims.py --skills-dir .claude/skills
    python3 scripts/verify-claims.py --ledger scripts/claim-ledger.json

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
DEFAULT_LEDGER = SCRIPT_DIR / "claim-ledger.json"

ALLOW_RE = re.compile(r"claim:\s*allow\b(?P<reason>[^\n]*)", re.IGNORECASE)
UNIT_ALIASES = {
    "req/min": "req/min", "req/minute": "req/min", "req/minutes": "req/min",
    "/min": "req/min", "req/mins": "req/min",
    "req/s": "req/s", "req/sec": "req/s", "req/second": "req/s",
    "req/seconds": "req/s", "/s": "req/s",
    "req/h": "req/h", "req/hr": "req/h", "req/hour": "req/h",
    "req/hours": "req/h", "/h": "req/h",
    "day": "days", "second": "seconds", "sec": "seconds", "secs": "seconds",
    "edit": "edits", "token": "tokens", "title": "titles", "result": "results",
}
RATE_SECONDS = {"req/s": 1.0, "req/min": 60.0, "req/h": 3600.0}
SKIP_DIRS = {"__pycache__", ".git", "node_modules"}


def normalize_unit(unit: str) -> str:
    u = (unit or "").strip().lower().replace(" ", "")
    u = u.replace("requests", "req").replace("request", "req")
    return UNIT_ALIASES.get(u, u)


def to_canonical(value: float, found_unit: str, canonical_unit: str) -> float | None:
    """Convert value from found_unit to canonical_unit, or None if incomparable."""
    fu, cu = normalize_unit(found_unit), normalize_unit(canonical_unit)
    if fu == cu:
        return value
    if fu in RATE_SECONDS and cu in RATE_SECONDS:
        return value * RATE_SECONDS[cu] / RATE_SECONDS[fu]
    return None


def parse_value(text: str) -> float:
    return float(text.replace(",", "").rstrip("+"))


def load_ledger(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data["entries"] if isinstance(data, dict) else data
    for entry in entries:
        entry["_patterns"] = [re.compile(p, re.IGNORECASE) for p in entry.get("patterns", [])]
    return entries


def allow_reason(line: str) -> tuple[bool, str | None]:
    """Return (marker_present, reason_or_None). A bare marker has no reason."""
    m = ALLOW_RE.search(line)
    if not m:
        return False, None
    reason = m.group("reason").strip(" \t-–—:()[]<>")
    return True, (reason if len(reason) >= 4 else None)


def scan_file(path: Path, entries: list[dict]) -> tuple[list[dict], int]:
    problems: list[dict] = []
    markers = 0
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (UnicodeDecodeError, OSError):
        return problems, markers
    for lineno, line in enumerate(lines, 1):
        has_marker, reason = allow_reason(line)
        if has_marker:
            markers += 1
        seen_topics: set[str] = set()
        for entry in entries:
            for pattern in entry["_patterns"]:
                for m in pattern.finditer(line):
                    gd = m.groupdict()
                    raw = gd.get("value")
                    if not raw:
                        continue
                    topic = entry["topic"]
                    if topic in seen_topics:
                        continue
                    value = parse_value(raw)
                    # A trailing K (e.g. "32K tokens") means 1024 tokens.
                    tail = line[m.end("value"):]
                    if tail[:1] == "K" or tail[:1] == "k":
                        value *= 1024
                    unit = gd.get("unit") or entry["unit"]
                    canonical = to_canonical(value, unit, entry["unit"])
                    bad = canonical is None or abs(canonical - float(entry["canonical_value"])) > 1e-6
                    if not bad:
                        continue
                    seen_topics.add(topic)
                    if has_marker:
                        if reason is None:
                            problems.append({
                                "file": str(path), "line": lineno, "topic": topic,
                                "found": f"{raw} {unit}".strip(),
                                "expected": f"{entry['canonical_value']} {entry['unit']}",
                                "reason": "claim: allow marker without a reason",
                            })
                        continue
                    problems.append({
                        "file": str(path), "line": lineno, "topic": topic,
                        "found": f"{raw} {unit}".strip(),
                        "expected": f"{entry['canonical_value']} {entry['unit']}",
                        "reason": f"conflicts with ledger ({entry['source_url']})",
                    })
    return problems, markers


def iter_files(skills_dir: Path):
    for path in sorted(skills_dir.rglob("*.md")):
        if not path.is_file() or path.suffix != ".md":
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        yield path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    ap.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    entries = load_ledger(args.ledger)
    files = list(iter_files(args.skills_dir))
    problems: list[dict] = []
    markers = 0
    for path in files:
        found, used = scan_file(path, entries)
        problems.extend(found)
        markers += used

    if args.json:
        print(json.dumps(problems, indent=2))
    else:
        for p in problems:
            print(f"  x {p['file']}:{p['line']}  {p['topic']}: found {p['found']}, "
                  f"expected {p['expected']}  ({p['reason']})")
        print(f"\n{len(files)} skill files scanned, {len(problems)} claim violation(s), "
              f"{markers} allow marker(s) used.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
