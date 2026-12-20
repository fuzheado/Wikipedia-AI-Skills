"""Tests for the Tier-2 claim verifiers:

  * scripts/verify-claims.py            — numeric claims vs scripts/claim-ledger.json
  * scripts/verify-cross-file-consistency.py — same constant, different values
  * scripts/verify-provenance.py        — last_verified dates and version provenance

Each verifier has a bad fixture, a good fixture, and a real-repo-clean test.
Offline throughout.
"""
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(
        name, REPO_ROOT / "scripts" / f"{name.replace('_', '-')}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


vc = _load("verify_claims")
vcf = _load("verify_cross_file_consistency")
vp = _load("verify_provenance")

LEDGER = vc.load_ledger(vc.DEFAULT_LEDGER)


def make_skill(base: Path, name: str, body: str, last_verified: str = "2026-12-17") -> Path:
    d = base / "skills" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\nlast_verified: {last_verified}\n---\n{body}\n")
    return d


# --------------------------------------------------------------------------
# verify-claims.py
# --------------------------------------------------------------------------

def test_claims_flags_conflicting_rate(tmp_path):
    d = make_skill(tmp_path, "t", "| Action API | 200 req/s (burst), 50 req/s (sustained) |")
    problems, markers = vc.scan_file(d / "SKILL.md", LEDGER)
    assert any(p["topic"] == "action_api_burst_rate" for p in problems)
    assert markers == 0


def test_claims_flags_wrong_autoconfirmed_edits(tmp_path):
    d = make_skill(tmp_path, "t", "Autoconfirmed (4 days, 500 edits) -> extended confirmed")
    problems, _ = vc.scan_file(d / "SKILL.md", LEDGER)
    assert [p["topic"] for p in problems] == ["autoconfirmed_min_edits"]


def test_claims_good_values_pass(tmp_path):
    d = make_skill(tmp_path, "t", "\n".join([
        "| Action API | unidentified: 10 req/min; compliant UA only: 200 req/min |",
        "Autoconfirmed (4 days, 10 edits)",
        "| `llm-qwen38-27b` | 262,144 tokens |",
        "| `llm-qwen36-27b` | 32K tokens |",
        "The per-second limits (15 req/s anonymous, 100 req/s authenticated).",
    ]))
    problems, markers = vc.scan_file(d / "SKILL.md", LEDGER)
    assert problems == []
    assert markers == 0


def test_claims_allow_marker_with_reason_suppresses(tmp_path):
    d = make_skill(tmp_path, "t",
                   "Autoconfirmed (4 days, 500 edits) <!-- claim: allow - historical value, see 2024 RfC -->")
    problems, markers = vc.scan_file(d / "SKILL.md", LEDGER)
    assert problems == []
    assert markers == 1


def test_claims_allow_marker_without_reason_is_flagged(tmp_path):
    d = make_skill(tmp_path, "t", "Autoconfirmed (4 days, 500 edits) <!-- claim: allow -->")
    problems, markers = vc.scan_file(d / "SKILL.md", LEDGER)
    assert markers == 1
    assert problems and "without a reason" in problems[0]["reason"]


def test_claims_ledger_entries_are_well_formed():
    raw = json.loads((REPO_ROOT / "scripts" / "claim-ledger.json").read_text())
    entries = raw["entries"]
    assert len(entries) >= 15
    for e in entries:
        for key in ("topic", "canonical_value", "unit", "source_url", "checked_at", "aliases"):
            assert key in e, (e.get("topic"), key)
        assert e["source_url"].startswith("http")
        assert e["verification"] in ("live", "read-only")
        assert e["patterns"]
    assert sum(1 for e in entries if e["verification"] == "live") >= 1
    assert sum(1 for e in entries if e["verification"] == "read-only") >= 1


def test_claims_repo_is_clean():
    assert vc.main(["--skills-dir", str(REPO_ROOT / ".claude" / "skills")]) == 0


# --------------------------------------------------------------------------
# verify-cross-file-consistency.py
# --------------------------------------------------------------------------

def test_cross_file_flags_autoconfirmed_disagreement(tmp_path):
    make_skill(tmp_path, "a", "Autoconfirmed (4 days, 500 edits)")
    make_skill(tmp_path, "b", "| `autoconfirmed` | Users 4+ days and 10+ edits |")
    files = list(vcf.iter_files(tmp_path / "skills"))
    problems = vcf.scan(files)
    rules = [p for p in problems if p["rule"] == "autoconfirmed-threshold"]
    assert rules
    named = {(p["file"], p["line"], p["other_file"], p["other_line"]) for p in rules}
    assert any("a/SKILL.md" in f and "b/SKILL.md" in of for f, _, of, _ in named)


def test_cross_file_flags_model_status_conflict(tmp_path):
    make_skill(tmp_path, "a", "| Readability | `readability:predict` | Active |")
    make_skill(tmp_path, "b", "| `readability` | ⚠️ 404 since 2026-12-15 |")
    files = list(vcf.iter_files(tmp_path / "skills"))
    problems = vcf.scan(files)
    assert any(p["rule"] == "model-status" for p in problems)


def test_cross_file_flags_unknown_host(tmp_path):
    make_skill(tmp_path, "a", "curl https://query.wikidata.org/sparql?query=...")
    make_skill(tmp_path, "b", "curl https://query-old.wikidata.org/sparql?query=...")
    files = list(vcf.iter_files(tmp_path / "skills"))
    problems = vcf.scan(files)
    host = [p for p in problems if p["rule"] == "service-endpoint-host"]
    assert host and "query-old.wikidata.org" in host[0]["message"]


def test_cross_file_good_case_is_clean(tmp_path):
    make_skill(tmp_path, "a", "Autoconfirmed (4 days, 10 edits)\ncurl https://query.wikidata.org/sparql")
    make_skill(tmp_path, "b", "| `autoconfirmed` | Users 4+ days and 10+ edits |\ncurl https://query-next.wikidata.org/sparql")
    files = list(vcf.iter_files(tmp_path / "skills"))
    assert vcf.scan(files) == []


def test_cross_file_repo_is_clean():
    assert vcf.main(["--skills-dir", str(REPO_ROOT / ".claude" / "skills")]) == 0


# --------------------------------------------------------------------------
# verify-provenance.py
# --------------------------------------------------------------------------

def test_provenance_flags_future_last_verified(tmp_path):
    d = make_skill(tmp_path, "t", "Some text.", last_verified="2027-01-01")
    violations, _ = vp.scan_file(d / "SKILL.md", vp.parse_date("2026-12-17"))
    assert any(v["rule"] == "future-date" for v in violations)


def test_provenance_flags_last_verified_older_than_body_claim(tmp_path):
    d = make_skill(tmp_path, "t", "Measured 2026-11-30: the endpoint answered 200.",
                   last_verified="2026-11-01")
    violations, _ = vp.scan_file(d / "SKILL.md", vp.parse_date("2026-12-17"))
    assert any(v["rule"] == "stale-frontmatter" for v in violations)


def test_provenance_flags_version_without_source(tmp_path):
    d = make_skill(tmp_path, "t", "pywikibot 11.6.0 crashes on warnings.")
    violations, _ = vp.scan_file(d / "SKILL.md", vp.parse_date("2026-12-17"))
    assert any(v["rule"] == "unattributed-version" for v in violations)


def test_provenance_accepts_version_with_source(tmp_path):
    d = make_skill(tmp_path, "t", "pywikibot 11.6.0 crashes on warnings (observed 2026-08-10).")
    violations, _ = vp.scan_file(d / "SKILL.md", vp.parse_date("2026-12-17"))
    assert violations == []


def test_provenance_warns_on_sourceless_reference(tmp_path):
    d = make_skill(tmp_path, "t", "Body.")
    refs = d / "references"
    refs.mkdir()
    (refs / "table.md").write_text("Measured 50 req/s in 2025.\n")
    violations, warnings = vp.scan_file(refs / "table.md", vp.parse_date("2026-12-17"))
    assert violations == []
    assert any(w["rule"] == "sourceless-reference" for w in warnings)


def test_provenance_good_case_is_clean(tmp_path):
    d = make_skill(tmp_path, "t", "Verified 2026-12-01: value is 10 req/min.\nPywikibot 9.0+ (see https://example.org/changelog).",
                   last_verified="2026-12-17")
    violations, warnings = vp.scan_file(d / "SKILL.md", vp.parse_date("2026-12-17"))
    assert violations == [] and warnings == []


def test_provenance_repo_is_clean():
    # No pinned --today: the repo legitimately carries observations newer than any
    # fixed date (2026-12-19 LiftWing re-probe), so pinning one turns a correct
    # last_verified into a "future date" failure. Compare against the real day.
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    assert vp.main(["--skills-dir", str(REPO_ROOT / ".claude" / "skills"),
                    "--today", today]) == 0
