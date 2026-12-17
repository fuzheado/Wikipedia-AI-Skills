#!/usr/bin/env python3
"""verify-cross-file-consistency.py — The same constant stated differently in
two skill files is a contradiction even when each file looks fine alone.

Six small, explainable rules:

  1. AUTOCONFIRMED THRESHOLD — "autoconfirmed (N days, M edits)" or
     "Users N+ days and M+ edits" must state the same (days, edits) pair in
     every file.
  2. GATEWAY RATE CLASSES — the 2026 per-minute gateway limits for the
     unidentified / user-agent-only / authenticated classes must agree
     across files (req/s and req/min are normalised before comparison).
  3. SERVICE ENDPOINT HOST — a URL that is recognisably a service endpoint
     (a `/sparql` URL on a wikidata.org host, a `/service/lw/inference`
     path, an EventStreams `/v2/stream` path, a wikiwho/xtools/commons-query
     host) must use that service's documented host in every file.
  4. DEFAULT PYTHON IMAGE — a claim that python3.X is the default Toolforge
     runtime must name the same python3.X in every file.
  5. SKILL vs REFERENCES DATE — a SKILL.md's `last_verified` must not be
     earlier than the most recent dated observation in its own
     references/*.md; the two dates cannot both hold. Reported against both
     the SKILL.md and the reference file.
  6. MODEL STATUS — a backticked model id marked "Active" in one file while
     another file says the same model is 404 / unavailable / retired /
     deprecated. Both the model table row and the status claim are named.

Every violation names both the offending file:line and the disagreeing
file:line (where one exists). User-Agent literals are deliberately NOT
compared: the corpus uses several placeholder UA strings by design, so there
is no single constant to disagree about.

Usage:
    python3 scripts/verify-cross-file-consistency.py
    python3 scripts/verify-cross-file-consistency.py --json
    python3 scripts/verify-cross-file-consistency.py --skills-dir .claude/skills

Exit codes: 0 = clean, 1 = violations found.
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"

ISO_DATE_RE = re.compile(r"\b(20\d\d-\d\d-\d\d)\b")
LAST_VERIFIED_RE = re.compile(r"^last_verified:\s*(\S+)\s*$", re.MULTILINE)

# Rule 1: autoconfirmed threshold pairs
AUTO_RE_A = re.compile(
    r"(?i)[Aa]utoconfirmed[^\n]{0,80}?(\d+)\s*\+?\s*days?[^\n]{0,20}?(\d+)\s*\+?\s*edits?")
AUTO_RE_B = re.compile(r"(?i)Users\s+(\d+)\+\s*days?\s+and\s+(\d+)\+\s*edits?")

# Rule 2: gateway rate classes -> (class, value, unit)
GATEWAY_PATTERNS = {
    "unidentified": re.compile(
        r"(?i)(?:unidentified|IP[- ]only)[^\n;]{0,45}?(\d[\d,]*)\s*"
        r"(req/min|req/s|/(?:min|s))"),
    "ua_only": re.compile(
        r"(?i)(?:Compliant User-Agent only|UA-only class|compliant UA only|UA only)"
        r"[^\n;]{0,30}?(\d[\d,]*)\s*(req/min|req/s|/(?:min|s))"),
    "authenticated": re.compile(
        r"(?i)(?:Authenticated \(logged-in session\)|authenticated \(bot password \+ cookies\)"
        r"|established editors)[^\n;]{0,20}?(\d[\d,]*)\s*(req/min|req/s|/(?:min|s))"),
}
RATE_SECONDS = {"req/s": 1.0, "req/min": 60.0, "/s": 1.0, "/min": 60.0}

# Rule 3: service endpoint hosts. Each signature captures the host of a URL
# that is recognisably that service's endpoint; allowed is the documented set.
SERVICE_ENDPOINTS = {
    "WDQS": {
        "pattern": re.compile(r"https?://(?P<host>[^/\s`\"')]*wikidata\.org[^/\s`\"')]*)/sparql"),
        "allowed": {"query.wikidata.org", "query-next.wikidata.org",
                    "query-scholarly-next.wikidata.org"},
    },
    "LiftWing": {
        "pattern": re.compile(r"https?://(?P<host>[^/\s`\"')]+)/service/lw/inference"),
        "allowed": {"api.wikimedia.org"},
    },
    "EventStreams": {
        "pattern": re.compile(r"https?://(?P<host>[^/\s`\"')]+)/v2/stream"),
        "allowed": {"stream.wikimedia.org"},
    },
    "CommonsQuery": {
        "pattern": re.compile(r"https?://(?P<host>[^/\s`\"')]*)/api/wikimedia-commons"),
        "allowed": {"qlever.dev", "qlever.cs.uni-freiburg.de",
                    "commons-query.wikimedia.org"},
    },
    "wikiwho": {
        "pattern": re.compile(r"https?://(?P<host>[^/\s`\"')]*wikiwho[^/\s`\"')]*)"),
        "allowed": {"wikiwho-api.wmcloud.org"},
    },
    "xtools": {
        "pattern": re.compile(r"https?://(?P<host>[^/\s`\"')]*xtools[^/\s`\"')]*)"),
        "allowed": {"xtools.wmcloud.org"},
    },
}

# Rule 4: default python image
PYTHON_DEFAULT_RE = re.compile(r"(?i)python3\.(\d+)[^\n]{0,45}?\b(default)\b")

# Rule 6: backticked model ids + their status on the same line
MODEL_ID_RE = re.compile(r"`([a-z][a-z0-9-]{2,})(?::predict)?`")
MODEL_UNAVAILABLE_RE = re.compile(r"(?i)\b404\b|unavailable|retired|deprecated|no longer")
MODEL_ACTIVE_RE = re.compile(r"(?i)\bactive\b")


def model_status(line: str) -> str | None:
    if MODEL_UNAVAILABLE_RE.search(line):
        return "unavailable"
    if MODEL_ACTIVE_RE.search(line) and not re.search(r"(?i)inactive|not active", line):
        return "active"
    return None

SKIP_DIRS = {"__pycache__", ".git", "node_modules"}


def iter_files(skills_dir: Path):
    for path in sorted(skills_dir.rglob("*.md")):
        if path.is_file() and not any(part in SKIP_DIRS for part in path.parts):
            yield path


def _add_conflicts(rule: str, occurrences: list[dict], problems: list[dict]):
    """Group occurrences by value; every occurrence in a non-singleton group
    set is reported against the first occurrence of a different value."""
    by_value = defaultdict(list)
    seen = set()
    for occ in occurrences:
        key = (occ["value"], occ["file"], occ["line"])
        if key in seen:
            continue
        seen.add(key)
        by_value[occ["value"]].append(occ)
    if len(by_value) < 2:
        return
    groups = list(by_value.items())
    for value, group in groups:
        other_value, other_group = next((v, g) for v, g in groups if v != value)
        ref = other_group[0]
        for occ in group:
            problems.append({
                "rule": rule,
                "file": occ["file"],
                "line": occ["line"],
                "other_file": ref["file"],
                "other_line": ref["line"],
                "message": f"{occ['label']} stated here as {occ['display']} but as "
                           f"{ref['display']} at {ref['file']}:{ref['line']}",
            })


def scan(files: list[Path]) -> list[dict]:
    problems: list[dict] = []
    auto_occs: list[dict] = []
    rate_occs: list[dict] = []
    python_occs: list[dict] = []
    host_occs: dict[str, list[dict]] = defaultdict(list)
    model_occs: list[dict] = []

    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        lines = text.splitlines()

        for lineno, line in enumerate(lines, 1):
            # Rule 1
            for pattern in (AUTO_RE_A, AUTO_RE_B):
                for m in pattern.finditer(line):
                    days, edits = int(m.group(1)), int(m.group(2))
                    auto_occs.append({
                        "value": (days, edits), "file": str(path), "line": lineno,
                        "label": "autoconfirmed threshold",
                        "display": f"{days} days / {edits} edits",
                    })

            # Rule 2
            for cls, pattern in GATEWAY_PATTERNS.items():
                for m in pattern.finditer(line):
                    raw_val = float(m.group(1).replace(",", ""))
                    unit = m.group(2)
                    per_min = raw_val * 60.0 / RATE_SECONDS[unit]
                    rate_occs.append({
                        "value": (cls, round(per_min)), "file": str(path), "line": lineno,
                        "label": f"gateway {cls} rate class",
                        "display": f"{raw_val:g} {unit} ({per_min:g} req/min)",
                    })

            # Rule 3
            for service, spec in SERVICE_ENDPOINTS.items():
                for m in spec["pattern"].finditer(line):
                    host = m.group("host").split(":")[0].lower()
                    host_occs[service].append({
                        "host": host, "allowed": spec["allowed"],
                        "file": str(path), "line": lineno,
                    })

            # Rule 4
            for m in PYTHON_DEFAULT_RE.finditer(line):
                ver = f"python3.{m.group(1)}"
                python_occs.append({
                    "value": ver, "file": str(path), "line": lineno,
                    "label": "default Python image", "display": ver,
                })

            # Rule 6
            status = model_status(line)
            if status:
                seen_models = set()
                for m in MODEL_ID_RE.finditer(line):
                    mid = m.group(1)
                    if mid in seen_models:
                        continue
                    seen_models.add(mid)
                    model_occs.append({
                        "model": mid, "status": status, "file": str(path),
                        "line": lineno,
                    })

        # Rule 5: SKILL.md last_verified vs its references
        if path.name == "SKILL.md":
            m = LAST_VERIFIED_RE.search(text)
            if m:
                lv_raw = m.group(1).strip().strip('"\'')
                try:
                    lv = date.fromisoformat(lv_raw)
                except ValueError:
                    lv = None
                ref_dir = path.parent / "references"
                if lv and ref_dir.is_dir():
                    newest = None  # (date_str, ref_path, lineno)
                    for ref in sorted(ref_dir.glob("*.md")):
                        try:
                            ref_lines = ref.read_text(encoding="utf-8").splitlines()
                        except (UnicodeDecodeError, OSError):
                            continue
                        for rlineno, rline in enumerate(ref_lines, 1):
                            for d in ISO_DATE_RE.findall(rline):
                                if newest is None or d > newest[0]:
                                    newest = (d, str(ref), rlineno)
                    if newest and newest[0] > lv_raw:
                        problems.append({
                            "rule": "skill-vs-references-date",
                            "file": str(path),
                            "line": 0,
                            "other_file": newest[1],
                            "other_line": newest[2],
                            "message": f"SKILL.md last_verified {lv_raw} predates dated "
                                       f"observation {newest[0]} at {newest[1]}:{newest[2]}",
                        })

    _add_conflicts("autoconfirmed-threshold", auto_occs, problems)

    # Rule 2 grouped per class
    for cls in GATEWAY_PATTERNS:
        _add_conflicts("gateway-rate-class", [o for o in rate_occs if o["value"][0] == cls],
                       problems)
    _add_conflicts("default-python-image", python_occs, problems)

    # Rule 3: any host outside the allowed set, reported against a known-good
    # occurrence in another file when one exists.
    for service, occs in host_occs.items():
        allowed = next((o["allowed"] for o in occs), set())
        good = [o for o in occs if o["host"] in allowed]
        seen_bad = set()
        for occ in occs:
            if occ["host"] in allowed:
                continue
            key = (occ["file"], occ["line"], occ["host"])
            if key in seen_bad:
                continue
            seen_bad.add(key)
            ref = next((g for g in good if g["file"] != occ["file"]), good[0] if good else None)
            problems.append({
                "rule": "service-endpoint-host",
                "file": occ["file"],
                "line": occ["line"],
                "other_file": ref["file"] if ref else "",
                "other_line": ref["line"] if ref else 0,
                "message": f"{service} endpoint uses host {occ['host']!r}, which is not "
                           f"one of {sorted(allowed)}"
                           + (f" (as used at {ref['file']}:{ref['line']})" if ref else ""),
            })

    # Rule 6: same model marked active in one file and unavailable in another
    by_model: dict[str, list[dict]] = defaultdict(list)
    for occ in model_occs:
        by_model[occ["model"]].append(occ)
    for model, occs in by_model.items():
        statuses = {o["status"] for o in occs}
        if len(statuses) < 2:
            continue
        for occ in occs:
            other = next((o for o in occs if o["status"] != occ["status"]
                          and o["file"] != occ["file"]), None)
            if other is None:
                continue
            problems.append({
                "rule": "model-status",
                "file": occ["file"],
                "line": occ["line"],
                "other_file": other["file"],
                "other_line": other["line"],
                "message": f"model {model!r} marked {occ['status']} here but "
                           f"{other['status']} at {other['file']}:{other['line']}",
            })
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    files = list(iter_files(args.skills_dir))
    problems = scan(files)
    if args.json:
        print(json.dumps(problems, indent=2))
    else:
        for p in problems:
            print(f"  x {p['file']}:{p['line']}  [{p['rule']}] {p['message']}")
        print(f"\n{len(files)} skill files scanned, {len(problems)} cross-file "
              f"inconsistency violation(s).")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
