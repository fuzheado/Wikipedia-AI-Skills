"""Tests for the Tier-2 structural/existence verifiers and their snapshots.

Every verifier must:
  1. pass on the real repo (no false positives), and
  2. flag its target bug class (no false negatives).

Covered here:
  * scripts/verify-phabricator-ids.py + refresh-phabricator-snapshot.py
  * scripts/verify-wikitext-templates.py + refresh-template-snapshot.py
  * scripts/verify-response-shapes.py + refresh-response-shapes.py
  * scripts/verify-version-claims.py
  * scripts/verify-sql-schema.py + refresh-sql-schema.py
"""
import importlib.util
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
SKILLS = REPO_ROOT / ".claude" / "skills"


def load(name: str):
    spec = importlib.util.spec_from_file_location(
        name.replace("-", "_"), SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


phab = load("verify-phabricator-ids")
phab_refresh = load("refresh-phabricator-snapshot")
templates = load("verify-wikitext-templates")
templates_refresh = load("refresh-template-snapshot")
shapes = load("verify-response-shapes")
shapes_refresh = load("refresh-response-shapes")
versions = load("verify-version-claims")
sqlschema = load("verify-sql-schema")
sqlschema_refresh = load("refresh-sql-schema")


def make_skill(tmp_path: Path, content: str, name: str = "test-skill") -> Path:
    d = tmp_path / "skills" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(content)
    return d


def write_json(path: Path, data) -> Path:
    path.write_text(json.dumps(data))
    return path


# ---------------------------------------------------------------------------
# 1. Phabricator task ids
# ---------------------------------------------------------------------------

def test_phabricator_repo_is_clean():
    assert phab.main(["--max-age-days", "0"]) == 0


def test_phabricator_snapshot_is_live_and_recorded():
    snap = json.loads((SCRIPTS / "phabricator-snapshot.json").read_text())
    assert snap["generated_at"]
    assert snap["api_authenticated"] in (True, False)
    assert "HTML fallback" in snap["method"] or "maniphest.search" in snap["method"]
    assert any(entry.get("title") for entry in snap["ids"].values())


def test_phabricator_extracts_task_ids_from_docs_and_code(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\nSee T74525 and T420680.\n")
    (d / "helper.py").write_text('TASK = "T146679"\n')
    (d / "run.sh").write_text("echo T66214\n")
    found = phab.collect_ids(tmp_path / "skills")
    assert {"T74525", "T420680", "T146679", "T66214"} <= set(found)


def test_phabricator_flags_id_not_in_snapshot(tmp_path):
    make_skill(tmp_path, "---\nname: test-skill\n---\nSee T999999.\n")
    snap = {"generated_at": "2026-12-17T00:00:00Z", "ids": {}}
    found = phab.collect_ids(tmp_path / "skills")
    problems, _ = phab.check(snap, found)
    assert len(problems) == 1
    assert problems[0]["id"] == "T999999"
    assert "not in phabricator-snapshot" in problems[0]["reason"]


def test_phabricator_flags_id_marked_missing(tmp_path):
    make_skill(tmp_path, "---\nname: test-skill\n---\nSee T999999.\n")
    snap = {"generated_at": "2026-12-17T00:00:00Z",
            "ids": {"T999999": {"missing": True, "http_status": 404}}}
    problems, _ = phab.check(snap, phab.collect_ids(tmp_path / "skills"))
    assert len(problems) == 1
    assert "does not exist on phabricator.wikimedia.org" in problems[0]["reason"]


def test_phabricator_existing_id_is_clean(tmp_path):
    make_skill(tmp_path, "---\nname: test-skill\n---\nSee T74525.\n")
    snap = {"generated_at": "2026-12-17T00:00:00Z",
            "ids": {"T74525": {"title": "harmonize namespaces", "http_status": 200}}}
    assert phab.check(snap, phab.collect_ids(tmp_path / "skills"))[0] == []


def test_phabricator_allow_marker_suppresses_and_is_reported(tmp_path, capsys):
    make_skill(tmp_path, "---\nname: test-skill\n---\nSee T999999  "
                         "verify-phabricator-ids: allow\n")
    snap = write_json(tmp_path / "snap.json",
                      {"generated_at": "2026-12-17T00:00:00Z", "ids": {}})
    rc = phab.main(["--skills-dir", str(tmp_path / "skills"),
                    "--snapshot", str(snap), "--max-age-days", "0"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "(allow)" in out and "1 allow-marked" in out


def test_phabricator_refresh_404_is_missing(monkeypatch):
    monkeypatch.setattr(phab_refresh, "_request", lambda url, data=None: (404, b"Not Found"))
    assert phab_refresh.fetch_html("T123456") == {"missing": True, "http_status": 404}


def test_phabricator_refresh_200_records_title(monkeypatch):
    html = b"<html><head><title>\xe2\x9a\x93 T74525 harmonize namespaces</title></head></html>"
    monkeypatch.setattr(phab_refresh, "_request", lambda url, data=None: (200, html))
    got = phab_refresh.fetch_html("T74525")
    assert got.get("missing") is not True
    assert got["title"] == "harmonize namespaces"


def test_phabricator_refresh_does_not_scan_sidebar_for_not_found(monkeypatch):
    """A live task page links to other tasks whose titles say 'does not exist';
    only the 404 page / missing <title> may mean the task is absent."""
    html = ("<html><head><title>\u2693 T299417 Normalize templatelinks table</title>"
            "</head><body>T330382: index \"tl_namespace\" does not exist</body></html>"
            ).encode()
    monkeypatch.setattr(phab_refresh, "_request", lambda url, data=None: (200, html))
    got = phab_refresh.fetch_html("T299417")
    assert got.get("missing") is not True
    assert got["title"] == "Normalize templatelinks table"


def test_phabricator_refresh_200_not_found_page_is_missing(monkeypatch):
    html = b"<html><head><title>404 Not Found</title></head><body>No such task</body></html>"
    monkeypatch.setattr(phab_refresh, "_request", lambda url, data=None: (200, html))
    assert phab_refresh.fetch_html("T999999").get("missing") is True


# ---------------------------------------------------------------------------
# 2. Wikitext templates
# ---------------------------------------------------------------------------

def test_templates_repo_is_clean():
    assert templates.main(["--max-age-days", "0"]) == 0


def test_templates_snapshot_records_wikis_and_dates():
    snap = json.loads((SCRIPTS / "template-snapshot.json").read_text())
    assert snap["generated_at"]
    assert "en.wikipedia.org" in snap["wikis"] and "commons.wikimedia.org" in snap["wikis"]
    assert snap["templates"]["Cite web"]["existing"] is True


def test_templates_flags_phantom_template(tmp_path):
    make_skill(tmp_path, "---\nname: test-skill\n---\nUse `{{cite legislation}}`.\n")
    snap = {"templates": {}, "wikis": ["en.wikipedia.org"]}
    found, _, _ = templates.collect_names(tmp_path / "skills")
    problems = templates.check(snap, found)
    assert len(problems) == 1
    assert problems[0]["template"] == "cite legislation"
    assert "not in template-snapshot" in problems[0]["reason"]


def test_templates_flags_template_marked_missing(tmp_path):
    make_skill(tmp_path, "---\nname: test-skill\n---\nUse `{{Column-start}}`.\n")
    snap = {"templates": {"Column-start": {"existing": False, "found_on": []}},
            "wikis": ["en.wikipedia.org", "commons.wikimedia.org"]}
    found, _, _ = templates.collect_names(tmp_path / "skills")
    problems = templates.check(snap, found)
    assert len(problems) == 1
    assert "does not exist on any of 2 wikis" in problems[0]["reason"]


def test_templates_existing_template_is_clean(tmp_path):
    make_skill(tmp_path, "---\nname: test-skill\n---\nUse `{{cite web}}` and `{{Infobox person}}`.\n")
    snap = {"templates": {"cite web": {"existing": True, "found_on": ["en.wikipedia.org"]},
                          "Infobox person": {"existing": True, "found_on": ["en.wikipedia.org"]}},
            "wikis": ["en.wikipedia.org"]}
    found, _, _ = templates.collect_names(tmp_path / "skills")
    assert templates.check(snap, found) == []


def test_templates_skip_parameters_magic_words_and_placeholders(tmp_path):
    make_skill(tmp_path, "---\nname: test-skill\n---\n"
                         "`{{{param|}}}` and `{{#if:x|y}}` and `{{FULLPAGENAME}}`\n"
                         "`{{YourTemplateName}}` and `{{Infobox ...}}`\n"
                         "Example `{{Outer}}` is a nesting demo.\n")
    found, _, placeholders = templates.collect_names(tmp_path / "skills")
    assert found == {}, found
    assert "Outer" in placeholders


def test_templates_allow_marker_is_honoured(tmp_path, capsys):
    make_skill(tmp_path, "---\nname: test-skill\n---\n"
                         "`{{Nope}}` <!-- verify-wikitext-templates: allow -->\n")
    snap = write_json(tmp_path / "snap.json", {"generated_at": "2026-12-17T00:00:00Z",
                                               "wikis": ["en.wikipedia.org"], "templates": {}})
    rc = templates.main(["--skills-dir", str(tmp_path / "skills"),
                         "--snapshot", str(snap), "--max-age-days", "0"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "1 allow-marked line(s)" in out


def test_templates_query_batch_resolves_normalization_and_redirects(monkeypatch):
    def fake_get(host, params):
        return {"query": {
            "normalized": [{"from": "Template:cite web", "to": "Template:Cite web"}],
            "redirects": [{"from": "Template:col-start", "to": "Template:Col-begin"}],
            "pages": [{"title": "Template:Cite web"},
                      {"title": "Template:Col-begin"},
                      {"title": "Template:Gone", "missing": True}]}}

    monkeypatch.setattr(templates_refresh, "_get", fake_get)
    got = templates_refresh.query_batch("en.wikipedia.org",
                                        ["cite web", "col-start", "Gone"])
    assert got == {"cite web": True, "col-start": True, "Gone": False}


# ---------------------------------------------------------------------------
# 3. API response shapes
# ---------------------------------------------------------------------------

def test_response_shapes_repo_is_clean():
    assert shapes.main(["--max-age-days", "0"]) == 0


def test_response_shapes_snapshot_has_date_and_pagetriagelist_shape():
    snap = json.loads((SCRIPTS / "response-shapes.json").read_text())
    assert snap["generated_at"]
    shape = snap["endpoints"]["pagetriagelist"]["shape"]
    assert "pages" in shape["pagetriagelist"]
    assert "query" not in shape


def test_response_shapes_flags_nested_query_pagetriagelist(tmp_path):
    """The known live bug: action=pagetriagelist returns the list at the top
    level; reading data['query']['pagetriagelist'] silently yields nothing."""
    d = make_skill(tmp_path, "---\nname: test-skill\n---\n")
    (d / "client.py").write_text(
        'def f(api):\n'
        '    data = api({"action": "pagetriagelist", "format": "json"})\n'
        '    return data.get("query", {}).get("pagetriagelist", [])\n')
    snap = {"generated_at": "2026-12-17T00:00:00Z", "endpoints": {
        "pagetriagelist": {"shape": {"pagetriagelist": {"pages": [{"pageid": "str"}]}}}}}
    problems, warnings, _ = shapes.check(tmp_path / "skills", snap)
    assert len(problems) == 1
    assert problems[0]["path"] == "query.pagetriagelist"
    assert "'query' is missing" in problems[0]["reason"]


def test_response_shapes_accepts_top_level_pages_read(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\n")
    (d / "client.py").write_text(
        'def f(api):\n'
        '    data = api({"action": "pagetriagelist", "format": "json"})\n'
        '    return data.get("pagetriagelist", {}).get("pages", [])\n')
    snap = {"generated_at": "2026-12-17T00:00:00Z", "endpoints": {
        "pagetriagelist": {"shape": {"pagetriagelist": {"pages": [{"pageid": "str"}]}}}}}
    problems, warnings, counts = shapes.check(tmp_path / "skills", snap)
    assert problems == []
    assert counts["chains"] >= 1


def test_response_shapes_unknown_endpoint_is_a_warning_not_a_violation(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\n")
    (d / "client.py").write_text(
        'def f(api):\n'
        '    data = api({"action": "query", "list": "recentchanges", "format": "json"})\n'
        '    return data["query"]["recentchanges"]\n')
    snap = {"generated_at": "2026-12-17T00:00:00Z", "endpoints": {
        "query+list=search": {"shape": {"query": {"search": [{"title": "str"}]}}}}}
    problems, warnings, _ = shapes.check(tmp_path / "skills", snap)
    assert problems == []
    assert any("unknown endpoint" in w["reason"] for w in warnings)


def test_response_shapes_shape_of_handles_lists_and_numeric_keys():
    shape = shapes_refresh.shape_of(
        {"query": {"pages": {"736": {"pageid": 736, "title": "A"}}},
         "batchcomplete": True, "continue": {"rvcontinue": "x"}})
    assert shape["query"]["pages"] == [{"pageid": "int", "title": "str"}]
    assert shape["batchcomplete"] == "bool"
    assert shape["continue"]["rvcontinue"] == "str"


# ---------------------------------------------------------------------------
# 4. Version claims
# ---------------------------------------------------------------------------

def test_version_claims_repo_is_clean():
    assert versions.main([]) == 0


def test_version_claims_flags_unattributed_claim(tmp_path):
    make_skill(tmp_path, "---\nname: test-skill\n---\n"
                         "Run pywikibot 11.6.0 for uploads.\n")
    claims, _ = versions.collect_claims(tmp_path / "skills")
    problems = versions.check(tmp_path / "skills", claims)
    kinds = [p["kind"] for p in problems]
    assert kinds == ["unattributed"]
    assert "no source URL and no date" in problems[0]["reason"]


def test_version_claims_accepts_claim_with_url_or_date(tmp_path):
    make_skill(tmp_path, "---\nname: test-skill\nlast_verified: 2026-12-17\n---\n"
                         "Requires Python 3.10+.\n")
    make_skill(tmp_path, "---\nname: other\n---\n"
                         "flask==3.1.0 per https://pypi.org/project/flask/.\n", name="other")
    claims, _ = versions.collect_claims(tmp_path / "skills")
    assert versions.check(tmp_path / "skills", claims) == []


def test_version_claims_flags_conflicting_pins_across_files(tmp_path):
    a = make_skill(tmp_path, "---\nname: a\nlast_verified: 2026-12-17\n---\n"
                             "```\nflask==3.1.0\n```\n", name="a")
    b = make_skill(tmp_path, "---\nname: b\nlast_verified: 2026-12-17\n---\n"
                             "```\nflask==3.2.0\n```\n", name="b")
    assert a and b
    claims, _ = versions.collect_claims(tmp_path / "skills")
    problems = versions.check(tmp_path / "skills", claims)
    assert len(problems) == 1
    assert problems[0]["kind"] == "contradiction"
    assert "flask" in problems[0]["reason"]


def test_version_claims_same_pin_in_two_files_is_clean(tmp_path):
    make_skill(tmp_path, "---\nname: a\nlast_verified: 2026-12-17\n---\nflask==3.1.0\n", name="a")
    make_skill(tmp_path, "---\nname: b\nlast_verified: 2026-12-17\n---\nflask==3.1.0\n", name="b")
    claims, _ = versions.collect_claims(tmp_path / "skills")
    assert versions.check(tmp_path / "skills", claims) == []


def test_version_claims_historical_versions_in_one_file_are_not_contradictions(tmp_path):
    make_skill(tmp_path, "---\nname: a\nlast_verified: 2026-12-17\n---\n"
                         "pywikibot 11.3.0 bug note.\npywikibot 11.6.0 bug note.\n")
    claims, _ = versions.collect_claims(tmp_path / "skills")
    assert versions.check(tmp_path / "skills", claims) == []


def test_version_claims_allow_marker_suppresses(tmp_path):
    make_skill(tmp_path, "---\nname: test-skill\n---\n"
                         "pywikibot 11.6.0  # verify-version-claims: allow\n")
    claims, marked = versions.collect_claims(tmp_path / "skills")
    assert versions.check(tmp_path / "skills", claims) == []
    assert marked


# ---------------------------------------------------------------------------
# 5. Offline SQL schema
# ---------------------------------------------------------------------------

def test_sql_schema_repo_is_clean():
    assert sqlschema.main(["--max-age-days", "0"]) == 0


def test_sql_schema_snapshot_has_sources_and_tables():
    snap = json.loads((SCRIPTS / "sql-schema.json").read_text())
    assert snap["generated_at"]
    assert all(s.get("url") and s.get("fetched_at") for s in snap["sources"])
    assert "page" in snap["tables"] and "categorylinks" in snap["tables"]
    assert "page_assessments" in snap["tables"]
    assert "revision_userindex" in snap["tables"]
    assert "page_title" in snap["tables"]["page"]["columns"]


def test_sql_schema_flags_unknown_table(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\n")
    (d / "q.sql").write_text("SELECT page_title FROM nosuchtable;\n")
    snap = json.loads((SCRIPTS / "sql-schema.json").read_text())
    problems, _, _, _ = sqlschema.check(tmp_path / "skills", snap)
    assert any("table 'nosuchtable' is not in sql-schema.json" in p["reason"]
               for p in problems)


def test_sql_schema_flags_qualified_column(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\n")
    (d / "q.sql").write_text("SELECT p.page_nosuch FROM page p;\n")
    snap = json.loads((SCRIPTS / "sql-schema.json").read_text())
    problems, _, _, _ = sqlschema.check(tmp_path / "skills", snap)
    assert len(problems) == 1
    assert problems[0]["sql"] == "p.page_nosuch"
    assert "does not exist on table 'page'" in problems[0]["reason"]


def test_sql_schema_flags_bare_column(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\n")
    (d / "q.sql").write_text("SELECT nosuchcolumn FROM page;\n")
    snap = json.loads((SCRIPTS / "sql-schema.json").read_text())
    problems, _, _, _ = sqlschema.check(tmp_path / "skills", snap)
    assert any(p["sql"] == "nosuchcolumn" for p in problems)


def test_sql_schema_good_query_is_clean(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\n")
    (d / "q.sql").write_text(
        "SELECT p.page_title, COUNT(*) AS n FROM page p "
        "JOIN categorylinks cl ON cl.cl_from = p.page_id "
        "WHERE p.page_namespace = 0 GROUP BY p.page_title;\n")
    snap = json.loads((SCRIPTS / "sql-schema.json").read_text())
    problems, _, _, _ = sqlschema.check(tmp_path / "skills", snap)
    assert problems == []


def test_sql_schema_checks_inside_subqueries(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\n")
    (d / "q.sql").write_text(
        "SELECT x.n FROM (SELECT cl.cl_to AS n FROM categorylinks cl) x;\n")
    snap = json.loads((SCRIPTS / "sql-schema.json").read_text())
    problems, _, _, _ = sqlschema.check(tmp_path / "skills", snap)
    assert any(p["sql"].endswith("cl_to") or "cl_to" in p["sql"] for p in problems)


def test_sql_schema_skips_system_schema_tables(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\n")
    (d / "q.sql").write_text(
        "SELECT table_name FROM information_schema.TABLES WHERE table_schema = DATABASE();\n")
    snap = json.loads((SCRIPTS / "sql-schema.json").read_text())
    problems, warnings, _, _ = sqlschema.check(tmp_path / "skills", snap)
    assert problems == []
    assert any("system table information_schema.TABLES skipped" in w["reason"]
               for w in warnings)


def test_sql_schema_allow_marker_suppresses(tmp_path):
    d = make_skill(tmp_path, "---\nname: test-skill\n---\n")
    (d / "q.sql").write_text(
        "-- verify-sql-schema: allow\nSELECT page_title FROM nosuchtable;\n")
    snap = json.loads((SCRIPTS / "sql-schema.json").read_text())
    problems, _, _, marked = sqlschema.check(tmp_path / "skills", snap)
    assert problems == []
    assert marked


def test_sql_schema_refresh_builds_tables_and_replica_view(tmp_path, monkeypatch):
    def fake_fetch(url):
        if "PageAssessments" in url:
            return [{"name": "page_assessments",
                     "columns": [{"name": "pa_page_id"}]}]
        if "PageTriage" in url:
            return [{"name": "pagetriage_page",
                     "columns": [{"name": "ptrp_page_id"}]}]
        return [{"name": "revision",
                 "columns": [{"name": "rev_id"}, {"name": "rev_page"}]}]

    out = tmp_path / "sql-schema.json"
    monkeypatch.setattr(sqlschema_refresh, "fetch_json", fake_fetch)
    monkeypatch.setattr(sqlschema_refresh, "OUT", out)
    monkeypatch.setattr(sqlschema_refresh.time, "sleep", lambda s: None)
    assert sqlschema_refresh.main([]) == 0
    snap = json.loads(out.read_text())
    assert set(snap["tables"]) == {"revision", "revision_userindex",
                                   "page_assessments", "pagetriage_page"}
    assert snap["tables"]["revision_userindex"]["view_over"] == "revision"
    assert snap["tables"]["revision_userindex"]["columns"] == ["rev_id", "rev_page"]
    assert all(s.get("fetched_at") for s in snap["sources"])
