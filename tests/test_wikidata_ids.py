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
        "Q5": {"type": "item", "label": "human", "aliases": [], "description": ""},
        "P106": {"type": "property", "label": "occupation",
                 "aliases": ["profession"], "description": "job a person does"},
        "Q13442814": {"type": "item", "label": "scholarly article",
                      "aliases": ["article", "academic paper"],
                      "description": "article in an academic publication"},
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


def test_extraction_includes_single_digit_ids(tmp_path):
    """Q5 (human) and P31 (instance of) are the most-cited ids in the corpus;
    a `\\d{2,}` pattern silently skipped them."""
    d = make_skill(tmp_path, "---\nname: test-skill\n---\nQ1 P2 Q5 P31 Q42 P123\n")
    assert sorted(verify.collect_ids(tmp_path / "skills")) == ["P123", "P2", "P31", "Q1", "Q42", "Q5"]


def test_scripts_and_json_are_scanned(tmp_path):
    """Ids in shipped code and data files count as much as ids in prose."""
    d = make_skill(tmp_path, "---\nname: test-skill\n---\nQ42\n")
    (d / "helper.py").write_text("P31_MOUNTAIN = 'Q8502'\n")
    (d / "fetch.sh").write_text("QID=Q515\n")
    (d / "data.json").write_text('{"instance": "P31"}\n')
    (d / "__pycache__").mkdir()
    (d / "__pycache__" / "junk.py").write_text("Q9999\n")
    found = verify.collect_ids(tmp_path / "skills")
    assert {"Q8502", "Q515"} <= set(found)
    assert "Q9999" not in found          # __pycache__ is skipped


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


def test_label_token_must_match_on_a_word_boundary():
    """'ion' is inside 'occupation' but is not a word in it."""
    entry = {"label": "occupation", "aliases": [], "description": "job of a person"}
    assert not verify.label_matches("ion", entry)
    assert verify.label_matches("occupation", entry)


def test_one_shared_word_cannot_carry_a_wrong_claim(tmp_path):
    """`| Q13442814 | Wikimedia list article |` shares only 'article' with
    'scholarly article' — at least half the claim's tokens must match."""
    make_skill(tmp_path, "---\nname: test-skill\n---\n"
                        "| Q13442814 | Wikimedia list article | For lists |\n")
    problems = verify.check_labels(SURFACE, verify.collect_label_claims(tmp_path / "skills"))
    assert len(problems) == 1
    assert problems[0]["id"] == "Q13442814"
    assert "scholarly article" in problems[0]["reason"]


def test_name_constant_mismatch_is_flagged(tmp_path):
    """`P31_MOUNTAIN = 'Q12136'` — Q12136 is a disease, not a mountain."""
    d = make_skill(tmp_path, "---\nname: test-skill\n---\n")
    (d / "pipeline.py").write_text("P31_MOUNTAIN = 'Q12136'\nP31_HUMAN = 'Q5'\n")
    claims = verify.collect_name_claims(tmp_path / "skills")
    assert [c[:2] for c in claims] == [("P31_MOUNTAIN", "Q12136"), ("P31_HUMAN", "Q5")]
    surface = {"ids": dict(SURFACE["ids"], Q12136={
        "type": "item", "label": "disease", "aliases": ["illness"],
        "description": "abnormal biological process"})}
    problems = verify.check_names(surface, claims)
    assert len(problems) == 1
    assert problems[0]["id"] == "Q12136"
    assert "P31_MOUNTAIN" in problems[0]["reason"]
    assert "disease" in problems[0]["reason"]


def test_shell_constant_is_checked(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\n")
    (d / "run.sh").write_text('export MOUNTAIN_QID="Q12136"\n')
    claims = verify.collect_name_claims(tmp_path / "skills")
    assert [c[:2] for c in claims] == [("MOUNTAIN_QID", "Q12136")]


def test_generic_constant_name_is_skipped():
    """A NAME with only generic tokens (ID, QID, DEFAULT, …) makes no claim."""
    entry = {"label": "Douglas Adams", "aliases": [], "description": ""}
    assert verify._name_tokens("DEFAULT_QID") == []
    assert verify.name_matches("DEFAULT_QID", entry)
    assert verify.name_matches("ID", entry)


def test_allow_marker_is_honoured_and_reported(tmp_path, capsys):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\n")
    (d / "pipeline.py").write_text(
        "P31_MOUNTAIN = 'Q12136'  # verify-wikidata-ids: allow\n")
    surface = tmp_path / "surface.json"
    surface.write_text(
        '{"generated_at": "2026-12-15T00:00:00Z", "ids": {"Q12136": '
        '{"type": "item", "label": "disease", "aliases": [], "description": ""}}}')
    rc = verify.main(["--skills-dir", str(tmp_path / "skills"),
                      "--surface", str(surface), "--max-age-days", "0"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "(allow)" in out and "verify-wikidata-ids: allow" in out
    assert "1 allow-marked" in out

