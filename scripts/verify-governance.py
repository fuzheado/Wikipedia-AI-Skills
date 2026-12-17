#!/usr/bin/env python3
"""verify-governance.py — Make staleness and reference provenance hard failures.

Why this exists: two freshness signals in this repo are warnings that still exit
0, so a stale ground-truth snapshot or a year-old skill never fails CI:

  * scripts/verify-freshness.py hard-fails only when a SKILL.md `last_verified`
    is older than 365 days (default `--max-age-days 365`);
  * scripts/verify-commands.py *warns* when scripts/command-registry.json is
    older than 120 days, then exits 0 if the skills still agree with the stale
    registry (a stale snapshot that stops teaching new flags passes silently);
  * scripts/verify-liftwing-models.py, verify-wiki-vocabulary.py and
    verify-wikidata-ids.py likewise print an age WARNING and exit 0.

This verifier turns those into a failing gate with documented thresholds, and
adds the missing half: provenance of `references/*.md`, which carry most of the
load-bearing claims but have no dates of their own.

THRESHOLDS (do not loosen one to make a run pass — add an allow marker instead)
------------------------------------------------------------------------------
SNAPSHOT_MAX_AGE_DAYS = 120
    Every `scripts/*.json` snapshot with a `generated_at` (or `last_refreshed`)
    field must be no older than 120 days. 120 is the window verify-commands.py
    already treats as the refresh cadence for the fastest-rotting ground truth
    (the Toolforge CLI surface), so this gate matches the tightest documented
    cadence rather than inventing a looser one. A snapshot older than its
    refresh window is not "old data" — it is a verifier comparing the skills
    against a world that may no longer exist, which makes a green run
    meaningless. A snapshot with no timestamp field at all also fails: an
    un-ageable snapshot can rot invisibly.

SKILL_MAX_AGE_DAYS = 180
    Every SKILL.md `last_verified` must be no older than 180 days. The existing
    verify-freshness.py default is 365 days; a year is two Wikimedia API change
    cycles and too long for a governance gate whose whole point is to surface
    drift early. 180 days = a half-yearly review, and it is a fixed constant,
    not a function of today's tree.

REFERENCE PROVENANCE
    `references/**/*.md` files carry the detailed claims, and none of them had
    a date of their own. Mechanism: a reference file with no `last_verified` of
    its own *inherits* the parent SKILL.md's `last_verified`, and that
    inheritance is only valid when the parent's date is at least as new as the
    newest ISO date asserted anywhere inside the reference (a measured-on date,
    an "as of" table date, or the reference's own `last_verified`). A reference
    may opt out of inheritance by declaring its own `last_verified: YYYY-MM-DD`
    in YAML frontmatter; that date is checked the same way (and must still not
    postdate the parent — bump the SKILL.md date when the reference was
    re-verified). Result: every reference is either self-dated or covered by a
    parent date that is proven to be >= every date it asserts.

ALLOW MARKERS (counted, never silent)
-------------------------------------
`scripts/governance-allow.txt` holds one line per exempt item:

    governance: allow <path-relative-to-repo-root> — <reason>

Each marker excuses only the named path, is printed with its reason and counted
in the summary (`--json` includes the list). Markers are for items that cannot
be fixed offline (a refresh needs SSH to the Toolforge bastion, or a date bump
needs live re-verification); they are not for moving a threshold.

Usage:
    python3 scripts/verify-governance.py
    python3 scripts/verify-governance.py --skills-dir .claude/skills
    python3 scripts/verify-governance.py --json

Exit codes: 0 = governance clean (or every finding allow-marked), 1 = violations.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"
DEFAULT_SCRIPTS_DIR = SCRIPT_DIR
DEFAULT_ALLOW_FILE = SCRIPT_DIR / "governance-allow.txt"

SNAPSHOT_MAX_AGE_DAYS = 120
SKILL_MAX_AGE_DAYS = 180

TIMESTAMP_FIELDS = ("generated_at", "last_refreshed")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ISO_DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
ALLOW_LINE_RE = re.compile(r"^\s*governance:\s*allow\s+(\S+)\s+[—–-]\s+(.+?)\s*$")


def parse_iso_date(value: str) -> date | None:
    if not DATE_RE.match(value or ""):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def parse_timestamp(value: str) -> datetime | None:
    """Parse an ISO-8601 snapshot timestamp; naive values are assumed UTC."""
    if not value:
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        try:
            dt = datetime.strptime(value.strip(), "%Y-%m-%d")
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def read_frontmatter(path: Path) -> dict:
    """Return YAML-subset frontmatter as a dict (same subset as verify-freshness)."""
    fm: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return fm
    if not lines or lines[0].strip() != "---":
        return fm
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" in line:
            k, v = line.split(":", 1)
            fm[k.strip()] = v.strip().strip("\"'")
    return fm


def load_allow_file(path: Path) -> dict[str, str]:
    """Parse `governance: allow <path> — <reason>` lines into {path: reason}."""
    allows: dict[str, str] = {}
    if not path.is_file():
        return allows
    for line in path.read_text(encoding="utf-8").splitlines():
        m = ALLOW_LINE_RE.match(line)
        if m:
            allows[m.group(1)] = m.group(2)
    return allows


def path_key(path: Path) -> str:
    """Stable repo-relative key used to match allow markers."""
    try:
        return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except (ValueError, OSError):
        return path.as_posix()


def check_snapshots(scripts_dir: Path, today: date):
    """Return (findings, checked_count) for scripts/*.json snapshots."""
    findings: list[dict] = []
    files = sorted(p for p in scripts_dir.glob("*.json") if p.is_file())
    for path in files:
        key = path_key(path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            findings.append({"kind": "snapshot", "path": key,
                             "message": f"{key}: snapshot is not readable JSON — {exc}"})
            continue
        if not isinstance(data, dict):
            findings.append({"kind": "snapshot", "path": key,
                             "message": f"{key}: snapshot has no timestamp object (top level is {type(data).__name__})"})
            continue
        raw_ts = next((str(data[f]) for f in TIMESTAMP_FIELDS if data.get(f)), "")
        if not raw_ts:
            findings.append({
                "kind": "snapshot", "path": key,
                "message": (f"{key}: snapshot has no {'/'.join(TIMESTAMP_FIELDS)} field — "
                            f"cannot be aged; refresh script must write one"),
            })
            continue
        ts = parse_timestamp(raw_ts)
        if ts is None:
            findings.append({
                "kind": "snapshot", "path": key,
                "message": f"{key}: snapshot timestamp unparseable: {raw_ts!r}",
            })
            continue
        age = (datetime.now(timezone.utc) - ts).days
        if age > SNAPSHOT_MAX_AGE_DAYS:
            findings.append({
                "kind": "snapshot", "path": key,
                "message": (f"{key}: stale snapshot — {raw_ts} is {age} days old "
                            f"(>{SNAPSHOT_MAX_AGE_DAYS}); refresh with scripts/refresh-*.py"),
            })
    return findings, len(files)


def check_skills(skills_dir: Path, today: date):
    """Return (findings, stats) for SKILL.md last_verified ages."""
    findings: list[dict] = []
    total = stale = 0
    for skill_md in sorted(skills_dir.rglob("SKILL.md")):
        total += 1
        key = path_key(skill_md)
        raw = read_frontmatter(skill_md).get("last_verified", "")
        verified = parse_iso_date(raw)
        if verified is None:
            findings.append({
                "kind": "skill", "path": key,
                "message": f"{key}: missing or malformed last_verified ({raw!r})",
            })
            continue
        if verified > today:
            findings.append({
                "kind": "skill", "path": key,
                "message": f"{key}: last_verified is in the future ({raw})",
            })
            continue
        age = (today - verified).days
        if age > SKILL_MAX_AGE_DAYS:
            stale += 1
            findings.append({
                "kind": "skill", "path": key,
                "message": (f"{key}: stale SKILL.md — last_verified {raw} is {age} days old "
                            f"(>{SKILL_MAX_AGE_DAYS}); re-verify and bump the date"),
            })
    return findings, {"skills": total, "stale_skills": stale}


def check_references(skills_dir: Path):
    """Return (findings, stats) for references/**/*.md provenance.

    A reference with no own `last_verified` inherits the parent SKILL.md date;
    the parent date must be >= every ISO date asserted inside the reference.
    """
    findings: list[dict] = []
    stats = {"refs": 0, "own": 0, "inherited": 0, "dated": 0, "newer": 0}
    for skill_md in sorted(skills_dir.rglob("SKILL.md")):
        ref_dir = skill_md.parent / "references"
        if not ref_dir.is_dir():
            continue
        skill_key = path_key(skill_md)
        skill_date = parse_iso_date(read_frontmatter(skill_md).get("last_verified", ""))
        for ref in sorted(ref_dir.rglob("*.md")):
            stats["refs"] += 1
            key = path_key(ref)
            fm = read_frontmatter(ref)
            own_raw = fm.get("last_verified", "")
            own = parse_iso_date(own_raw) if own_raw else None
            if own_raw and own is None:
                findings.append({
                    "kind": "reference", "path": key,
                    "message": f"{key}: reference has malformed last_verified ({own_raw!r})",
                })
                continue
            if own is not None:
                stats["own"] += 1
            else:
                stats["inherited"] += 1
            text = ref.read_text(encoding="utf-8", errors="replace")
            asserted = [d for d in ISO_DATE_RE.findall(text) if parse_iso_date(d)]
            if own is not None:
                asserted.append(own_raw)
            newest = max(asserted) if asserted else None
            if asserted:
                stats["dated"] += 1
            if skill_date is None:
                findings.append({
                    "kind": "reference", "path": key,
                    "message": (f"{key}: reference has no parent date to inherit — "
                                f"{skill_key} has no valid last_verified"),
                })
                continue
            newest_date = parse_iso_date(newest) if newest else None
            if newest_date is not None and newest_date > skill_date:
                stats["newer"] += 1
                findings.append({
                    "kind": "reference", "path": key,
                    "message": (f"{key}: reference asserts {newest} which is newer than "
                                f"parent {skill_key} last_verified {skill_date.isoformat()}"),
                })
    return findings, stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    ap.add_argument("--scripts-dir", type=Path, default=DEFAULT_SCRIPTS_DIR,
                    help="directory holding the scripts/*.json snapshots")
    ap.add_argument("--allow-file", type=Path, default=DEFAULT_ALLOW_FILE)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)

    if not args.skills_dir.is_dir():
        print(f"error: no such skills directory: {args.skills_dir}", file=sys.stderr)
        return 1
    if not args.scripts_dir.is_dir():
        print(f"error: no such scripts directory: {args.scripts_dir}", file=sys.stderr)
        return 1

    today = date.today()
    allows = load_allow_file(args.allow_file)

    snap_findings, n_snapshots = check_snapshots(args.scripts_dir, today)
    skill_findings, skill_stats = check_skills(args.skills_dir, today)
    ref_findings, ref_stats = check_references(args.skills_dir)
    all_findings = snap_findings + skill_findings + ref_findings

    violations: list[dict] = []
    used_allows: dict[str, str] = {}
    for f in all_findings:
        reason = allows.get(f["path"])
        if reason is not None:
            used_allows[f["path"]] = reason
            f["allow_reason"] = reason
        else:
            violations.append(f)

    unused_allows = sorted(k for k in allows if k not in used_allows)
    n_over_snapshots = sum(1 for f in snap_findings if "stale snapshot" in f["message"])

    if args.json:
        print(json.dumps({
            "snapshots": {"checked": n_snapshots,
                          "over_threshold": n_over_snapshots,
                          "max_age_days": SNAPSHOT_MAX_AGE_DAYS},
            "skills": {**skill_stats, "max_age_days": SKILL_MAX_AGE_DAYS},
            "references": ref_stats,
            "violations": violations,
            "allow_marked": [{"path": p, "reason": r} for p, r in sorted(used_allows.items())],
            "unused_allow_markers": unused_allows,
        }, indent=2))
    else:
        for v in violations:
            print(f"  x {v['message']}")
        for f in all_findings:
            if "allow_reason" in f:
                print(f"  (allow) {f['path']} — {f['allow_reason']}")
        for key in unused_allows:
            print(f"  ! unused allow marker: {key}")
        print(
            f"\n{n_snapshots} snapshot(s) checked, {n_over_snapshots} stale "
            f"(max age {SNAPSHOT_MAX_AGE_DAYS}d); "
            f"{skill_stats['skills']} SKILL.md checked, {skill_stats['stale_skills']} stale "
            f"(max age {SKILL_MAX_AGE_DAYS}d); "
            f"{ref_stats['refs']} reference file(s) checked "
            f"({ref_stats['own']} own last_verified, {ref_stats['inherited']} inherited, "
            f"{ref_stats['dated']} assert dates, {ref_stats['newer']} newer than parent); "
            f"{len(violations)} governance violation(s), "
            f"{len(used_allows)} allow-marked item(s), "
            f"{len(unused_allows)} unused allow marker(s)."
        )
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
