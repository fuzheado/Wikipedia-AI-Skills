"""Tests for scripts/verify-liftwing-models.py (retired LiftWing model ids)."""
import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "verify_liftwing_models", REPO_ROOT / "scripts" / "verify-liftwing-models.py")
vl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vl)

SURFACE = {"generated_at": "2026-12-15T00:00:00Z",
           "models": {"articlequality": {"predict": 500, "chat": 404, "exists": True},
                      "readability": {"predict": 404, "chat": 404, "exists": False}}}


def make_skill(tmp_path: Path, content: str) -> Path:
    d = tmp_path / "skills" / "test-skill"
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(content)
    return d


def test_collects_model_ids_from_urls_and_llm_backticks(tmp_path):
    make_skill(tmp_path, "---\nname: t\n---\n"
               "POST /models/articlequality:predict and `llm-qwen3-14b` chat.\n")
    got = vl.collect_models(tmp_path / "skills")
    assert set(got) == {"articlequality", "llm-qwen3-14b"}


def test_unknown_model_is_flagged(tmp_path):
    make_skill(tmp_path, "---\nname: t\n---\nPOST /models/llm-imaginary:predict\n")
    problems = vl.check(SURFACE, vl.collect_models(tmp_path / "skills"))
    assert any(p["model"] == "llm-imaginary" and "not in liftwing-surface" in p["reason"]
               for p in problems)


def test_retired_model_is_flagged_unless_acknowledged(tmp_path, monkeypatch):
    make_skill(tmp_path, "---\nname: t\n---\nPOST /models/readability:predict\n")
    cited = vl.collect_models(tmp_path / "skills")
    monkeypatch.setattr(vl, "KNOWN_RETIRED", set())
    assert any("404" in p["reason"] for p in vl.check(SURFACE, cited))
    monkeypatch.setattr(vl, "KNOWN_RETIRED", {"readability"})
    assert vl.check(SURFACE, cited) == []


def test_repo_surface_is_clean():
    assert vl.main(["--max-age-days", "0"]) == 0
