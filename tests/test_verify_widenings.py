"""Tests for the widened rules in the four offline verifiers.

Each widened rule gets a bad fixture that must fail and a good case that must
pass, plus a real-repo-clean check for every verifier.
"""

import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS = REPO_ROOT / ".claude" / "skills"
SURFACE = REPO_ROOT / "scripts" / "rest-surface.json"


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


vw = _load("verify_wiki_vocabulary_widen", "verify-wiki-vocabulary.py")
mul = _load("verify_mul_labels_widen", "verify-mul-labels.py")
rest = _load("verify_rest_enums_widen", "verify-rest-enums.py")
sparql = _load("verify_sparql_v2_widen", "verify-sparql-v2.py")

VOCAB_SNAPSHOT = {
    "generated_at": "2026-12-17T00:00:00Z",
    "languages": ["en", "mul", "fr", "de", "zh", "zh-hans"],
    "namespaces": {"0": "", "6": "File", "14": "Category",
                   "828": "Module", "1728": "Campaign", "1729": "Campaign talk"},
}


def _write_skill(tmp_path, rel, body):
    p = tmp_path / "skills" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body)
    return p


# ---------------------------------------------------------------------------
# verify-wiki-vocabulary widenings
# ---------------------------------------------------------------------------

def test_vocab_single_quoted_language_bad_and_good(tmp_path):
    bad = _write_skill(tmp_path, "s/a/SKILL.md",
                       "wikibase:language 'en,zz-invented'\n")
    assert any(p["term"] == "zz-invented" for p in vw.scan_file(bad, VOCAB_SNAPSHOT))
    good = _write_skill(tmp_path, "s/b/SKILL.md",
                        "wikibase:language '[AUTO_LANGUAGE],mul,en'\n")
    assert vw.scan_file(good, VOCAB_SNAPSHOT) == []


def test_vocab_url_query_and_header_language_codes(tmp_path):
    bad_body = (
        "https://example.org/w/api.php?action=query&uselang=zz-uselang\n"
        "https://example.org/w/api.php?setlang=zz-setlang\n"
        "https://example.org/api?languages=zz-langs\n"
        "Accept-Language: zz-header, en;q=0.9\n"
    )
    bad = _write_skill(tmp_path, "s/bad/SKILL.md", bad_body)
    terms = {p["term"] for p in vw.scan_file(bad, VOCAB_SNAPSHOT)}
    assert {"zz-uselang", "zz-setlang", "zz-langs", "zz-header"} <= terms

    good_body = (
        "https://example.org/w/api.php?action=query&uselang=fr&setlang=de\n"
        "https://example.org/api?languages=en|mul|fr\n"
        'Accept-Language: fr-CH, fr;q=0.9, en;q=0.8\n'
    )
    good = _write_skill(tmp_path, "s/good/SKILL.md", good_body)
    assert vw.scan_file(good, VOCAB_SNAPSHOT) == []


def test_vocab_scans_python_and_shell_files(tmp_path):
    snapshot = tmp_path / "snap.json"
    snapshot.write_text(json.dumps(VOCAB_SNAPSHOT))
    root = tmp_path / "bad"
    (root / "s" / "x").mkdir(parents=True)
    (root / "s" / "x" / "asset.py").write_text(
        "LANG = 'wikibase:language \"en,zz-py\"'\n")
    (root / "s" / "x" / "run.sh").write_text(
        'curl "https://example.org/w/api.php?uselang=zz-sh"\n')
    assert vw.main(["--skills-dir", str(root), "--snapshot", str(snapshot),
                    "--max-age-days", "0"]) == 1

    root2 = tmp_path / "good"
    (root2 / "s" / "x").mkdir(parents=True)
    (root2 / "s" / "x" / "asset.py").write_text(
        "LANG = \"wikibase:language 'en,mul'\"\n")
    (root2 / "s" / "x" / "run.sh").write_text(
        'curl "https://example.org/w/api.php?uselang=fr"\n')
    assert vw.main(["--skills-dir", str(root2), "--snapshot", str(snapshot),
                    "--max-age-days", "0"]) == 0


def test_vocab_widened_namespace_ids_and_ns_form(tmp_path):
    bad = _write_skill(
        tmp_path, "s/bad/SKILL.md",
        "WHERE page_namespace = 9999\nand ns=9899\n")
    terms = {p["term"] for p in vw.scan_file(bad, VOCAB_SNAPSHOT)}
    assert {"9999", "9899"} <= terms

    good = _write_skill(
        tmp_path, "s/good/SKILL.md",
        "WHERE page_namespace = 1728\nand ns=828 and namespace 14\n")
    assert vw.scan_file(good, VOCAB_SNAPSHOT) == []


def test_vocab_real_repo_is_clean():
    assert vw.main(["--skills-dir", str(SKILLS), "--max-age-days", "0"]) == 0


# ---------------------------------------------------------------------------
# verify-mul-labels widenings
# ---------------------------------------------------------------------------

def test_mul_single_language_label_request(tmp_path):
    bad = _write_skill(
        tmp_path, "s/bad/SKILL.md",
        "https://www.wikidata.org/w/api.php?action=wbgetentities"
        "&props=labels&languages=en\n")
    problems, _ = mul.scan_file(bad, tmp_path / "skills")
    assert any("single-language label request without mul" in p for p in problems)

    for body in (
        "https://www.wikidata.org/w/api.php?action=wbgetentities"
        "&props=labels&languages=en|mul\n",
        "https://www.wikidata.org/w/api.php?action=wbgetentities"
        "&props=labels&languages=en&languagefallback=1\n",
        # non-label catalogue filter is out of scope
        "https://wsindex.toolforge.org/books/?languages=en&page_size=2\n",
    ):
        good = _write_skill(tmp_path, "s/good/SKILL.md", body)
        problems, _ = mul.scan_file(good, tmp_path / "skills")
        assert problems == [], (body, problems)


def test_mul_json_python_list_form(tmp_path):
    bad = _write_skill(
        tmp_path, "s/bad/SKILL.md", 'params = {"languages": ["en", "fr"]}\n')
    problems, _ = mul.scan_file(bad, tmp_path / "skills")
    assert any("multi-language label request without mul" in p for p in problems)

    good = _write_skill(
        tmp_path, "s/good/SKILL.md", 'params = {"languages": ["en", "fr", "mul"]}\n')
    problems, _ = mul.scan_file(good, tmp_path / "skills")
    assert problems == []


def test_mul_url_encoded_pipe_is_decoded(tmp_path):
    bad = _write_skill(
        tmp_path, "s/bad/SKILL.md",
        "curl 'https://www.wikidata.org/w/api.php?action=wbgetentities"
        "&props=labels&languages=en%7Cfr'\n")
    problems, _ = mul.scan_file(bad, tmp_path / "skills")
    assert any("multi-language label request without mul" in p for p in problems)

    good = _write_skill(
        tmp_path, "s/good/SKILL.md",
        "curl 'https://www.wikidata.org/w/api.php?action=wbgetentities"
        "&props=labels&languages=en%7Cfr%7Cmul'\n")
    problems, _ = mul.scan_file(good, tmp_path / "skills")
    assert problems == []


def test_mul_reader_content_trigger_covers_new_paths(tmp_path):
    skills = tmp_path / "skills"
    _write_skill(tmp_path, "brand/new/reader.py",
                 'r = api("https://www.wikidata.org/w/api.php", '
                 '{"action": "wbgetentities", "props": "labels"})\n')
    problems = mul.scan_label_readers(skills)
    assert any("brand/new/reader.py" in p for p in problems)

    _write_skill(tmp_path, "brand/new/good.py",
                 'LANGUAGES = "en|mul"\nr = api(..., props="labels")\n')
    # The bad reader is still there, so check only the good file is not flagged.
    problems = mul.scan_label_readers(skills)
    assert not any("brand/new/good.py" in p for p in problems)


def test_mul_allow_marker_still_suppresses_and_counts(tmp_path):
    p = _write_skill(
        tmp_path, "s/x/SKILL.md",
        'bd:serviceParam wikibase:language "en".  # verify-mul-labels: allow (demo)\n')
    problems, marked = mul.scan_file(p, tmp_path / "skills")
    assert problems == [] and len(marked) == 1


def test_mul_real_repo_is_clean():
    assert mul.main(["--skills-dir", str(SKILLS)]) == 0


# ---------------------------------------------------------------------------
# verify-rest-enums widenings
# ---------------------------------------------------------------------------

def _run_rest(skills_dir):
    old = sys.argv
    sys.argv = ["verify-rest-enums.py", "--skills-dir", str(skills_dir),
                "--surface", str(SURFACE)]
    try:
        return rest.main()
    finally:
        sys.argv = old


def test_rest_unknown_module_is_a_violation(tmp_path):
    bad = _write_skill(
        tmp_path, "s/x/SKILL.md",
        "https://wikimedia.org/api/rest_v1/metrics/pagevews/top/en.wikipedia/all-access/2026/05/20\n")
    assert _run_rest(tmp_path / "skills") == 1

    good = _write_skill(
        tmp_path, "s/x/SKILL.md",
        "https://wikimedia.org/api/rest_v1/metrics/pageviews/top/en.wikipedia/all-access/2026/05/20\n")
    assert _run_rest(tmp_path / "skills") == 0


def test_rest_truncated_segment_is_not_prefix_exempt(tmp_path):
    bad = _write_skill(
        tmp_path, "s/x/SKILL.md",
        "GET /metrics/pageviews/top\n")
    assert _run_rest(tmp_path / "skills") == 1

    good = _write_skill(
        tmp_path, "s/x/SKILL.md",
        "Base: https://wikimedia.org/api/rest_v1/metrics/pageviews/\n"
        "GET /metrics/pageviews/top/en.wikipedia/all-access/2026/05/20\n")
    assert _run_rest(tmp_path / "skills") == 0


def test_rest_cue_skip_is_windowed_not_whole_line(tmp_path):
    body = (
        "`agent_type` (user/spider/automated) "
        + ("padding " * 25)
        + "warning: never returns a value because HTTP 400\n"
    )
    _write_skill(tmp_path, "s/x/SKILL.md", body)
    assert _run_rest(tmp_path / "skills") == 1

    good = _write_skill(
        tmp_path, "s/x/SKILL.md",
        "`agent_type` (spider | user — no `automated`; the value returns HTTP 400)\n")
    assert _run_rest(tmp_path / "skills") == 0


def test_rest_real_repo_is_clean():
    assert _run_rest(SKILLS) == 0


# ---------------------------------------------------------------------------
# verify-sparql-v2 widenings
# ---------------------------------------------------------------------------

def _sparql_skills(tmp_path, body, suffix=".md"):
    p = tmp_path / "skills" / "s" / ("SKILL.md" if suffix == ".md" else "q" + suffix)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body)
    return tmp_path / "skills"


def test_sparql_single_quoted_and_full_iri_datetimes(tmp_path):
    bad = _sparql_skills(
        tmp_path, "```sparql\nSELECT ?i WHERE { ?i wdt:P569 '1952-03-11'^^xsd:dateTime }\n```\n")
    v, _ = sparql.scan(bad)
    assert [x["rule"] for x in v] == ["non-SPARQL-1.1 date literal"]

    bad2 = tmp_path / "b2"
    bad2_skills = _sparql_skills(
        bad2,
        "```sparql\nSELECT ?i WHERE { ?i wdt:P569 "
        '"1952-03-11"^^<http://www.w3.org/2001/XMLSchema#dateTime> }\n```\n')
    v, _ = sparql.scan(bad2_skills)
    assert [x["rule"] for x in v] == ["non-SPARQL-1.1 date literal"]

    good = tmp_path / "g"
    good_skills = _sparql_skills(
        good,
        "```sparql\nSELECT ?i WHERE { ?i wdt:P569 '1952-03-11T00:00:00'^^xsd:date }\n```\n")
    v, _ = sparql.scan(good_skills)
    assert v == []


def test_sparql_inline_code_in_prose_is_scanned(tmp_path):
    bad = _sparql_skills(
        tmp_path,
        "Example: `SELECT ?x WHERE { ?x wdt:P569 \"1952-03-11\"^^xsd:dateTime }`\n")
    v, _ = sparql.scan(bad)
    assert [x["rule"] for x in v] == ["non-SPARQL-1.1 date literal"]

    good = _sparql_skills(
        tmp_path / "g",
        "Example: `SELECT ?x WHERE { ?x wdt:P569 \"1952-03-11T00:00:00\"^^xsd:date }`\n")
    v, _ = sparql.scan(good)
    assert v == []


def test_sparql_url_encoded_shell_lines_are_decoded(tmp_path):
    encoded = ("query=SELECT%20%3Fx%20WHERE%20%7B%20%3Fx%20wdt%3AP569%20"
               "%221952-03-11%22%5E%5Exsd%3AdateTime%20%7D")
    bad = _sparql_skills(tmp_path, "QUERY='" + encoded + "'\n", suffix=".sh")
    v, _ = sparql.scan(bad)
    assert [x["rule"] for x in v] == ["non-SPARQL-1.1 date literal"]

    good_encoded = ("query=SELECT%20%3Fx%20WHERE%20%7B%20%3Fx%20wdt%3AP569%20"
                    "%221952-03-11T00%3A00%3A00%22%5E%5Exsd%3Adate%20%7D")
    good = _sparql_skills(tmp_path / "g", "QUERY='" + good_encoded + "'\n", suffix=".sh")
    v, _ = sparql.scan(good)
    assert v == []


def test_sparql_rq_and_sparql_files_are_scanned(tmp_path):
    for i, suffix in enumerate((".rq", ".sparql")):
        root = tmp_path / str(i)
        skills = _sparql_skills(
            root,
            'SELECT ?i WHERE { ?i wdt:P569 "1952-03-11"^^xsd:dateTime }\n',
            suffix=suffix)
        v, _ = sparql.scan(skills)
        assert [x["rule"] for x in v] == ["non-SPARQL-1.1 date literal"]

    good_root = tmp_path / "good"
    skills = _sparql_skills(
        good_root,
        'SELECT ?i WHERE { ?i wdt:P569 "1952-03-11T00:00:00"^^xsd:date }\n',
        suffix=".rq")
    v, _ = sparql.scan(skills)
    assert v == []


def test_sparql_allow_marker_is_per_query_not_per_block(tmp_path):
    body = (
        "```sparql\n"
        "# sparql-v2-allow: first query kept for v1 readers\n"
        "SELECT ?x WHERE { SERVICE wikibase:mwapi { ?x ?y ?z } }\n"
        "\n"
        "SELECT ?f WHERE { ?f bd:sample ?s }\n"
        "```\n"
    )
    skills = _sparql_skills(tmp_path, body)
    v, _ = sparql.scan(skills)
    assert [x["rule"] for x in v] == ["bd:sample"]

    good_body = (
        "```sparql\n"
        "# sparql-v2-allow: first query kept for v1 readers\n"
        "SELECT ?x WHERE { SERVICE wikibase:mwapi { ?x ?y ?z } }\n"
        "\n"
        "# sparql-v2-allow: second query kept for v1 readers\n"
        "SELECT ?f WHERE { ?f bd:sample ?s }\n"
        "```\n"
    )
    good = _sparql_skills(tmp_path / "g", good_body)
    v, _ = sparql.scan(good)
    assert v == []


def test_sparql_real_repo_is_clean():
    violations, checked = sparql.scan(SKILLS)
    assert checked > 0
    assert violations == [], [f"{v['file']}:{v['line']} {v['rule']}" for v in violations]
