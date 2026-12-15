"""Tests for scripts/verify-wiki-vocabulary.py (language codes, namespace ids).

The verifier catches invented MediaWiki vocabulary: a `wikibase:language "xx"`
code the site does not support, or a namespace id that does not exist. These
tests keep it honest without touching the network.
"""
import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

_spec = importlib.util.spec_from_file_location(
    "verify_wiki_vocabulary", REPO_ROOT / "scripts" / "verify-wiki-vocabulary.py")
vw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vw)

SNAPSHOT = {"generated_at": "2026-12-15T00:00:00Z",
            "languages": ["en", "mul", "de", "fr"],
            "namespaces": {"0": "", "1": "Talk", "6": "File", "14": "Category"}}


def make_skill(tmp_path: Path, content: str) -> Path:
    d = tmp_path / "skills" / "test-skill"
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(content)
    return d


def test_valid_language_and_namespace_pass(tmp_path):
    d = make_skill(tmp_path, '---\nname: t\n---\n'
                   'SERVICE wikibase:label { bd:serviceParam wikibase:language "[AUTO_LANGUAGE],mul,en". }\n'
                   'WHERE lt_namespace = 14 AND page_namespace = 0\n')
    assert vw.scan_file(d / "SKILL.md", SNAPSHOT) == []


def test_unknown_language_code_is_flagged(tmp_path):
    d = make_skill(tmp_path, "---\nname: t\n---\n"
                   'wikibase:language "en,zz-invented"\n')
    problems = vw.scan_file(d / "SKILL.md", SNAPSHOT)
    assert any(p["term"] == "zz-invented" for p in problems)


def test_templated_language_tokens_are_skipped(tmp_path):
    d = make_skill(tmp_path, "---\nname: t\n---\n"
                   'wikibase:language "[AUTO_LANGUAGE],%s,{user_lang},en"\n')
    assert vw.scan_file(d / "SKILL.md", SNAPSHOT) == []


def test_unknown_namespace_is_flagged(tmp_path):
    d = make_skill(tmp_path, "---\nname: t\n---\n"
                   "page_namespace = 99\n")
    problems = vw.scan_file(d / "SKILL.md", SNAPSHOT)
    assert any(p["term"] == "99" for p in problems)


def test_repo_snapshot_is_clean():
    assert vw.main(["--max-age-days", "0"]) == 0
