"""Tests for scripts/verify-wikidata-ids.py and scripts/refresh-wikidata-surface.py.

The verifier guards the "hallucinated identifier" bug class: a QID one digit off
(Q4200 for Q42), a property id where an item belongs, or an id that does not
exist at all. These tests keep the checker honest — it must pass on the real
repo and must flag each failure mode.
"""
import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


verify = load("verify-wikidata-ids")
refresh = load("refresh-wikidata-surface")

SURFACE = {
    "generated_at": "2026-12-15T00:00:00Z",
    "ids": {
        "Q42": {"type": "item"},
        "P31": {"type": "property"},
        "Q999999999": {"missing": True},
    },
}


def make_skill(tmp_path: Path, content: str) -> Path:
    d = tmp_path / "skills" / "test-skill"
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(content)
    return d


def test_clean_when_every_id_exists_with_the_right_type(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\nQ42 is a person, P31 instance of.\n")
    found = verify.collect_ids(tmp_path / "skills")
    assert verify.check(SURFACE, found) == []


def test_flags_id_not_in_snapshot(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\nSee Q4200.\n")
    found = verify.collect_ids(tmp_path / "skills")
    problems = verify.check(SURFACE, found)
    assert len(problems) == 1
    assert problems[0]["id"] == "Q4200"
    assert "not in wikidata-surface" in problems[0]["reason"]


def test_flags_id_marked_missing(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\nSee Q999999999.\n")
    problems = verify.check(SURFACE, verify.collect_ids(tmp_path / "skills"))
    assert len(problems) == 1
    assert "does not exist on Wikidata" in problems[0]["reason"]


def test_flags_prefix_type_mismatch(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\nQ31 and P42.\n")
    surface = {"generated_at": SURFACE["generated_at"],
               "ids": {"Q31": {"type": "property"}, "P42": {"type": "item"}}}
    problems = verify.check(surface, verify.collect_ids(tmp_path / "skills"))
    reasons = {p["id"]: p["reason"] for p in problems}
    assert reasons["Q31"] == "is a property, cited as a item"
    assert reasons["P42"] == "is a item, cited as a property"


def test_extraction_requires_two_digits(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\nQ1 P2 Q42 P31 Q123\n")
    assert sorted(verify.collect_ids(tmp_path / "skills")) == ["P31", "Q123", "Q42"]


def test_repo_snapshot_is_clean():
    """The committed snapshot must cover every id cited in the skills."""
    assert verify.main(["--max-age-days", "0"]) == 0


def test_refresh_treats_empty_missing_string_as_absent(monkeypatch):
    """wbgetentities reports absence as `"missing": ""` — an empty string, which
    is falsy. A truthiness test silently records the id as present."""
    monkeypatch.setattr(refresh, "_get", lambda params: {"entities": {
        "Q42": {"id": "Q42", "type": "item"},
        "Q999999999": {"id": "Q999999999", "missing": ""}}})
    results = {}
    refresh.fetch_batch(["Q42", "Q999999999"], results)
    assert results["Q42"]["type"] == "item"
    assert results["Q999999999"] == {"missing": True}


def test_refresh_records_out_of_range_id_and_continues(monkeypatch):
    """An out-of-range id makes the whole batch answer `no-such-entity`; the
    offender must be recorded missing and the rest of the batch retried."""
    calls = []

    def fake_get(params):
        ids = params["ids"].split("|")
        calls.append(ids)
        if "Q999999999999" in ids:
            return {"error": {"code": "no-such-entity", "id": "Q999999999999"}}
        return {"entities": {i: {"id": i, "type": "item" if i[0] == "Q" else "property"}
                             for i in ids}}

    monkeypatch.setattr(refresh, "_get", fake_get)
    results = {}
    refresh.fetch_batch(["Q42", "Q999999999999", "P31"], results)
    assert results["Q999999999999"] == {"missing": True}
    assert results["Q42"]["type"] == "item"
    assert results["P31"]["type"] == "property"
    assert len(calls) == 2


def test_label_row_claims_are_extracted(tmp_path):
    make_skill(tmp_path, "---\nname: test-skill\n---\n| Q12136 | mountain | Geographic features |\n")
    claims = verify.collect_label_claims(tmp_path / "skills")
    assert claims == [("Q12136", "mountain", "skills/test-skill/SKILL.md:4")]


def test_placeholder_label_rows_are_skipped(tmp_path):
    make_skill(tmp_path, "---\nname: test-skill\n---\n| P31 | `<type> edition` |\n| P373 | `{{evt}}` |\n")
    assert verify.collect_label_claims(tmp_path / "skills") == []


def test_label_mismatch_is_flagged(tmp_path):
    make_skill(tmp_path, "---\nname: test-skill\n---\n| Q12136 | mountain | Geographic |\n")
    surface = {"ids": {"Q12136": {"type": "item", "label": "disease",
                                  "aliases": ["illness"],
                                  "description": "abnormal biological process"}}}
    problems = verify.check_labels(surface, verify.collect_label_claims(tmp_path / "skills"))
    assert len(problems) == 1
    assert "disease" in problems[0]["reason"]


def test_label_alias_is_accepted():
    entry = {"label": "film", "aliases": ["motion picture"], "description": ""}
    assert verify.label_matches("motion picture", entry)
    assert not verify.label_matches("mountain", entry)
