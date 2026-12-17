#!/usr/bin/env python3
"""verify-wikidata-ids.py — Check every Wikidata Q/P id cited in the skills
against the ground-truth snapshot (scripts/wikidata-surface.json).

Catches the "hallucinated identifier" class: `Q4200` instead of `Q42` (a digit
off), or a property id cited where an item belongs. The snapshot records
existence and entity type from a batched `wbgetentities` call
(scripts/refresh-wikidata-surface.py), so this check is fully offline.

The scan covers docs *and* shipped code/data (`.md`, `.py`, `.sh`, `.json`):
an id in a script is as load-bearing as one in prose, and a typo in a lookup
table ships a wrong answer. Single-digit ids are included — `Q5` (human) and
`P31` (instance of) are the most-cited entities in the skills, so a `\\d{2,}`
pattern skips most of the corpus.

Checks:
  1. every Q…/P… token in any scanned skill file is present in the snapshot
  2. an entry the snapshot marks missing (not on Wikidata) is a violation
  3. the entity type matches the prefix — Q = item, P = property
  4. a table row `| Q123 | label |` (or `| P123 | label |`) must have its claimed
     label agree with Wikidata's label/aliases/description — this catches a
     **valid id with the wrong meaning** (`| Q12136 | mountain |` when Q12136 is
     "disease"); placeholder cells (`<type>`, `{{…}}`) are skipped.
     Tokens match on word boundaries, never as substrings (`| P106 | ion |`
     does not pass against "occupation"), and at least half the claim's
     significant tokens must match — a one-word overlap is a coincidence
     (`| Q13442814 | Wikimedia list article |` fails against "scholarly article")
  5. a `NAME = 'Q123'` / `NAME="Q123"` constant in Python or shell whose NAME
     carries a label must agree with the id's real label (`P31_MOUNTAIN =
     'Q12136'` fails because Q12136 is "disease"). Generic tokens in the NAME
     (`QID`, `ID`, `DEFAULT`, …) are ignored; a NAME with no label-bearing
     token is skipped and counted in the summary
  6. (warning only) the snapshot is not older than --max-age-days

Escape hatch: a constant line that must keep a name/label mismatch on purpose
gets the marker `verify-wikidata-ids: allow` at the end of the line. Marked
lines are counted and reported, so the escape hatch cannot hide silently.

Usage:
    python3 scripts/verify-wikidata-ids.py
    python3 scripts/verify-wikidata-ids.py --json
    python3 scripts/verify-wikidata-ids.py --skills-dir .claude/skills
    python3 scripts/verify-wikidata-ids.py --max-age-days 0   # disable staleness warning

Exit codes: 0 = clean, 1 = violations found.

Residual gap: this proves an id exists and is the right kind of entity — not
that it means what the prose claims it means. A valid-but-wrong QID passes.
To check meaning, ask the data which values a property actually uses with a
histogram query — see "Finding the legitimate values for a property" in
.claude/skills/wikimedia-commons-sdc/references/sdc-properties.md.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"
DEFAULT_SURFACE = SCRIPT_DIR / "wikidata-surface.json"

ALLOW_MARKER = "verify-wikidata-ids: allow"

ID_RE = re.compile(r"\b([QP]\d+)\b")
ROW_RE = re.compile(r"^\|\s*`?([QP]\d+)`?\s*\|\s*([^|]+?)\s*\|")
# NAME = 'Q123' / NAME="Q123" / export NAME='Q123' / NAME: str = 'Q123'
CONST_RE = re.compile(
    r"^\s*(?:export\s+|local\s+|readonly\s+|const\s+)?"
    r"([A-Za-z_][A-Za-z0-9_]*)\s*"
    r"(?::\s*[A-Za-z_][\w\[\], .|]*)?=\s*['\"]([QP]\d+)['\"]")
EXPECTED_TYPE = {"Q": "item", "P": "property"}
SCAN_SUFFIXES = {".md", ".py", ".sh", ".json"}
CODE_SUFFIXES = {".py", ".sh"}
SKIP_DIR_NAMES = {"__pycache__", ".git", "node_modules"}
# Tokens in a constant's NAME that say nothing about the entity's label:
# `P31_MOUNTAIN` is about "mountain", `DEFAULT_QID` is about nothing.
GENERIC_NAME_TOKENS = {
    "q", "p", "qid", "qids", "id", "ids", "wikidata", "wd", "entity", "item",
    "items", "property", "props", "const", "default", "example", "sample",
    "test", "template", "value", "mock", "fake", "demo", "temp", "tmp",
}


def iter_files(skills_dir: Path):
    """Every scannable skill file: docs and shipped code/data alike."""
    for path in sorted(skills_dir.rglob("*")):
        if not path.is_file() or path.suffix not in SCAN_SUFFIXES:
            continue
        if any(part in SKIP_DIR_NAMES for part in path.parts):
            continue
        yield path


def load_surface(path: Path) -> dict:
    return json.loads(path.read_text())


def collect_ids(skills_dir: Path) -> dict[str, list[str]]:
    """Map each cited id to the files that cite it."""
    found: dict[str, list[str]] = {}
    for path in iter_files(skills_dir):
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for qid in sorted(set(ID_RE.findall(text))):
            found.setdefault(qid, []).append(str(path.relative_to(skills_dir.parent)))
    return found


def check(surface: dict, found: dict[str, list[str]]) -> list[dict]:
    ids = surface.get("ids", {})
    problems: list[dict] = []
    for qid, files in sorted(found.items()):
        where = files[0] + (f" (+{len(files) - 1} more)" if len(files) > 1 else "")
        entry = ids.get(qid)
        if entry is None:
            problems.append({
                "id": qid, "file": where,
                "reason": "not in wikidata-surface (run scripts/refresh-wikidata-surface.py)"})
            continue
        if entry.get("missing"):
            problems.append({"id": qid, "file": where,
                             "reason": "does not exist on Wikidata"})
            continue
        want = EXPECTED_TYPE.get(qid[0])
        got = entry.get("type")
        if want and got and got != want:
            problems.append({"id": qid, "file": where,
                             "reason": f"is a {got}, cited as a {want}"})
    return problems


def collect_label_claims(skills_dir: Path) -> list[tuple[str, str, str]]:
    """Table rows of the form `| Q123 | Label |` (or `| P123 | label |`)."""
    claims: list[tuple[str, str, str]] = []
    for md in sorted(skills_dir.rglob("*.md")):
        rel = str(md.relative_to(skills_dir.parent))
        for i, line in enumerate(md.read_text(encoding="utf-8").splitlines(), 1):
            m = ROW_RE.match(line)
            if not m:
                continue
            qid, claim = m.group(1), m.group(2).strip()
            if not claim or any(ch in claim for ch in "<>{}"):
                continue  # placeholder cell, not a label claim
            claims.append((qid, claim, f"{rel}:{i}"))
    return claims


def _tokens(text: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", text.lower()) if len(t) >= 3]


def _vocab(entry: dict) -> str:
    return " ".join(
        [entry.get("label", "")] + list(entry.get("aliases") or [])
        + [entry.get("description", "")]).lower()


def _has_word(token: str, vocab: str) -> bool:
    """True when `token` occurs in `vocab` as a whole word, not as a substring
    ('ion' is not in 'occupation')."""
    return re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", vocab) is not None


def label_matches(claim: str, entry: dict) -> bool:
    """True when at least half the significant words of the claim occur, on a
    word boundary, in the id's label, aliases or description. Lenient enough
    for paraphrases (film/motion picture), strict enough that one shared word
    ('article' in "Wikimedia list article" vs "scholarly article") cannot carry
    a wrong claim."""
    vocab = _vocab(entry)
    if not vocab.strip():
        return True          # nothing to compare against
    toks = _tokens(claim)
    if not toks:
        return True          # claim too short to judge
    hits = sum(1 for t in toks if _has_word(t, vocab))
    return hits >= (len(toks) + 1) // 2


def check_labels(surface: dict, claims: list[tuple[str, str, str]]) -> list[dict]:
    ids = surface.get("ids", {})
    problems: list[dict] = []
    for qid, claim, where in claims:
        entry = ids.get(qid)
        if not entry or entry.get("missing"):
            continue         # existence problems are reported by check()
        if label_matches(claim, entry):
            continue
        problems.append({
            "id": qid, "file": where,
            "reason": f"claims {claim!r} but Wikidata label is {entry.get('label', '')!r}"})
    return problems


def collect_name_claims(skills_dir: Path) -> list[tuple[str, str, str, bool]]:
    """`NAME = 'Q123'` constants in Python and shell whose NAME implies a label.

    Returns (name, id, where, allow-marked) tuples."""
    claims: list[tuple[str, str, str, bool]] = []
    for path in iter_files(skills_dir):
        if path.suffix not in CODE_SUFFIXES:
            continue
        rel = str(path.relative_to(skills_dir.parent))
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            m = CONST_RE.match(line)
            if not m:
                continue
            name, qid = m.group(1), m.group(2)
            claims.append((name, qid, f"{rel}:{i}", ALLOW_MARKER in line))
    return claims


def _name_tokens(name: str) -> list[str]:
    """Label-bearing tokens of a constant NAME (generic ones dropped)."""
    return [t for t in re.split(r"[^a-z]+", name.lower())
            if len(t) >= 3 and t not in GENERIC_NAME_TOKENS]


def name_matches(name: str, entry: dict) -> bool:
    """True when a label-bearing token of `name` occurs in the id's label,
    aliases or description. A NAME with no label-bearing token is skipped."""
    toks = _name_tokens(name)
    if not toks:
        return True
    vocab = _vocab(entry)
    if not vocab.strip():
        return True
    return any(_has_word(t, vocab) for t in toks)


def check_names(surface: dict, claims: list[tuple[str, str, str, bool]]) -> list[dict]:
    ids = surface.get("ids", {})
    problems: list[dict] = []
    for name, qid, where, marked in claims:
        if marked:
            continue         # escape hatch, counted and reported by main()
        entry = ids.get(qid)
        if not entry or entry.get("missing"):
            continue         # existence problems are reported by check()
        if name_matches(name, entry):
            continue
        problems.append({
            "id": qid, "file": where,
            "reason": (f"constant {name} = {qid!r} implies a label, but "
                       f"Wikidata label is {entry.get('label', '')!r}")})
    return problems


def surface_age_days(surface: dict) -> int | None:
    ts = surface.get("generated_at")
    if not ts:
        return None
    try:
        when = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - when).days


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--surface", type=Path, default=DEFAULT_SURFACE)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--max-age-days", type=int, default=180,
                    help="warn when the snapshot is older than N days (0 = disable)")
    args = ap.parse_args(argv)

    surface = load_surface(args.surface)
    age = surface_age_days(surface)
    if args.max_age_days and age is not None and age > args.max_age_days:
        print(f"WARNING: wikidata surface is {age} days old — run "
              f"scripts/refresh-wikidata-surface.py to re-verify the ids "
              f"(last: {surface.get('generated_at')})", file=sys.stderr)

    found = collect_ids(args.skills_dir)
    problems = check(surface, found)
    claims = collect_label_claims(args.skills_dir)
    problems += check_labels(surface, claims)
    name_claims = collect_name_claims(args.skills_dir)
    problems += check_names(surface, name_claims)
    marked = [where for _, _, where, is_marked in name_claims if is_marked]

    if args.json:
        print(json.dumps(problems, indent=2))
        for m in marked:
            print(f"(allow) {m} carries the '{ALLOW_MARKER}' marker", file=sys.stderr)
    else:
        for p in problems:
            print(f"  x {p['id']} ({p['file']}): {p['reason']}")
        for m in marked:
            print(f"  (allow) {m} carries the '{ALLOW_MARKER}' marker")
        files = list(iter_files(args.skills_dir))
        by_suffix = {s: sum(1 for p in files if p.suffix == s) for s in sorted(SCAN_SUFFIXES)}
        breakdown = ", ".join(f"{by_suffix[s]} {s}" for s in sorted(SCAN_SUFFIXES))
        generic_only = sum(1 for n, _, _, _ in name_claims if not _name_tokens(n))
        print(f"\n{len(files)} skill files scanned ({breakdown}), {len(found)} distinct ids, "
              f"{len(claims)} label rows, {len(name_claims)} id constants "
              f"({generic_only} with a generic-only name), {len(marked)} allow-marked "
              f"constant(s), {len(problems)} violation(s) found.")

    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
