"""Tests for scripts/verify-api.py — the Action API module, parameter NAME and
parameter VALUE verifier.

The verifier guards bug classes the old name-only check could not see:

  * a parameter VALUE the live API rejects (`rvprop=totallyfake`,
    `format=jsonn`, `siprop=bogus`, `generator=totallyfake`)
  * a percent-encoded value that slipped past the `|`-token filter
    (`prop=revisions%7Cbogus`)
  * a real parameter used on the wrong module (`action=parse&iiurlwidth=800` —
    `iiurlwidth` is imageinfo-only) — parameter names are checked per module,
    not against one global union
  * calls that never spell out an api.php URL: python dict literals
    (`{"action": "query", "rvprop": "totallyfake"}`) and curl bodies
    (`--data-urlencode "rvprop=totallyfake"`) in .md, .py and .sh files

And the tests keep the verifier honest about its documented leniency:
booleans (`redirects=1`), `action=raw` (index.php), nested `json.dumps`
payloads, templated placeholders and calls that are explicitly labelled as a
bad example must not be flagged.

Offline throughout — the surface file is checked in and no request is made here.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS = REPO_ROOT / ".claude" / "skills"
SURFACE_PATH = REPO_ROOT / "scripts" / "api-surface.json"
SURFACE = json.loads(SURFACE_PATH.read_text())

_SPEC = importlib.util.spec_from_file_location(
    "verify_api", REPO_ROOT / "scripts" / "verify-api.py"
)
api = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(api)


def make_skill(tmp_path: Path, body: str, name: str = "SKILL.md",
               subdir: str = "test-skill") -> Path:
    d = tmp_path / "skills" / subdir
    d.mkdir(parents=True, exist_ok=True)
    f = d / name
    f.write_text(body)
    return d


def scan(path: Path, stats: dict | None = None) -> list[str]:
    return api.scan_file(path, SURFACE, stats)


# ---------------------------------------------------------------------------
# The verifier must PASS on the real repo, and must actually be checking values
# ---------------------------------------------------------------------------

def test_repo_is_clean():
    stats = api.new_stats()
    problems = []
    for f in sorted(SKILLS.rglob("*")):
        if f.is_file() and f.suffix in api.SKILL_SUFFIXES:
            problems.extend(api.scan_file(f, SURFACE, stats))
    assert problems == [], "\n".join(problems)
    # value checking is live, not vacuous
    assert stats["calls"] > 400
    assert stats["dict"] > 100 and stats["curl"] > 20
    assert stats["value_tokens"] > 300
    assert len(stats["value_pairs"]) > 60


def test_cli_passes_on_real_repo(capsys):
    assert api.main(["--skills-dir", str(SKILLS),
                     "--surface", str(SURFACE_PATH)]) == 0
    out = capsys.readouterr().out
    assert "0 API violation(s)" in out


def test_cli_fails_on_bad_fixture(tmp_path, capsys):
    d = make_skill(tmp_path, (
        "```bash\ncurl 'https://en.wikipedia.org/w/api.php?action=query"
        "&prop=revisions&rvprop=totallyfake&format=json'\n```\n"))
    code = api.main(["--skills-dir", str(tmp_path / "skills"),
                     "--surface", str(SURFACE_PATH)])
    assert code == 1
    assert "unknown value for rvprop" in capsys.readouterr().out


def test_cli_json_output_is_a_list(tmp_path, capsys):
    d = make_skill(tmp_path, (
        "```bash\ncurl 'https://en.wikipedia.org/w/api.php?action=query"
        "&format=jsonn'\n```\n"))
    code = api.main(["--skills-dir", str(tmp_path / "skills"),
                     "--surface", str(SURFACE_PATH), "--json"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload, list)
    assert any("format" in p for p in payload)


# ---------------------------------------------------------------------------
# Surface file: enumerated values and the per-module maps are populated
# ---------------------------------------------------------------------------

def test_surface_records_enumerated_values():
    values = SURFACE["param_values"]
    assert "content" in values["rvprop"]
    assert "totallyfake" not in values["rvprop"]
    assert "statistics" in values["siprop"]
    assert values["format"] == ["json", "jsonfm", "none", "rawfm", "xml", "xmlfm"]
    assert "allpages" in values["generator"]
    assert "totallyfake" not in values["generator"]
    assert len(values) > 200


def test_surface_records_per_module_parameters():
    modules = SURFACE["module_params"]
    assert "rvprop" in modules["query+revisions"]
    assert "iiurlwidth" not in modules["query+revisions"]
    assert "iiurlwidth" in modules["query+imageinfo"]
    assert "prop" in modules["action:parse"]
    assert "format" in modules["main"]
    # module-dependent enums: `prop` means different things per module
    per_mod = SURFACE["param_values_by_module"]["prop"]
    assert "revisions" in per_mod["query"]
    assert "wikitext" in per_mod["action:parse"]
    assert "wikitext" not in per_mod["query"]


def test_surface_is_backwards_compatible():
    for key in ("action", "query", "action_props", "params"):
        assert key in SURFACE, f"missing pre-existing key {key}"
    assert "revisions" in SURFACE["query"]["prop"]
    assert "wikitext" in SURFACE["action_props"]["parse"]
    assert len(SURFACE["params"]) > 1000


# ---------------------------------------------------------------------------
# Bad enumerated VALUES
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("url,expected", [
    ("https://en.wikipedia.org/w/api.php?action=query&prop=revisions"
     "&rvprop=totallyfake&format=json", "unknown value for rvprop"),
    ("https://en.wikipedia.org/w/api.php?action=query&format=jsonn",
     "unknown value for format"),
    ("https://en.wikipedia.org/w/api.php?action=query&meta=siteinfo"
     "&siprop=bogus&format=json", "unknown value for siprop"),
    ("https://en.wikipedia.org/w/api.php?action=query"
     "&generator=totallyfake&format=json", "unknown value for generator"),
    ("https://en.wikipedia.org/w/api.php?action=parse&page=X&prop=wikitext"
     "&contentmodel=bogus&format=json", "unknown value for contentmodel"),
])
def test_flags_bad_enum_value(tmp_path, url, expected):
    d = make_skill(tmp_path, f"```bash\ncurl '{url}'\n```\n")
    problems = scan(d / "SKILL.md")
    assert any(expected in p for p in problems), problems


def test_value_error_names_the_offending_value(tmp_path):
    d = make_skill(tmp_path, (
        "```bash\ncurl 'https://en.wikipedia.org/w/api.php?action=query"
        "&prop=revisions&rvprop=content|totallyfake&format=json'\n```\n"))
    problems = scan(d / "SKILL.md")
    assert len(problems) == 1
    assert "unknown value for rvprop: 'totallyfake'" in problems[0]
    assert "allowed:" in problems[0]


def test_accepts_real_enum_values(tmp_path):
    d = make_skill(tmp_path, (
        "```bash\ncurl 'https://en.wikipedia.org/w/api.php?action=query"
        "&prop=revisions&rvprop=content|timestamp|user&rvslots=main"
        "&meta=siteinfo&siprop=general|statistics&format=json'\n```\n"))
    assert scan(d / "SKILL.md") == []


# ---------------------------------------------------------------------------
# Percent-encoded pipes must not defeat the token filter
# ---------------------------------------------------------------------------

def test_flags_percent_encoded_bad_module_token(tmp_path):
    d = make_skill(tmp_path, (
        "```bash\ncurl 'https://en.wikipedia.org/w/api.php?action=query"
        "&prop=revisions%7Cbogus&format=json'\n```\n"))
    problems = scan(d / "SKILL.md")
    assert any("unknown query prop=bogus" in p for p in problems), problems


def test_flags_percent_encoded_bad_enum_value(tmp_path):
    d = make_skill(tmp_path, (
        "```bash\ncurl 'https://en.wikipedia.org/w/api.php?action=query"
        "&prop=revisions&rvprop=content%7Ctotallyfake&format=json'\n```\n"))
    problems = scan(d / "SKILL.md")
    assert any("unknown value for rvprop: 'totallyfake'" in p for p in problems)


def test_accepts_percent_encoded_real_token(tmp_path):
    d = make_skill(tmp_path, (
        "```bash\ncurl 'https://en.wikipedia.org/w/api.php?action=query"
        "&prop=revisions%7Cinfo&format=json'\n```\n"))
    assert scan(d / "SKILL.md") == []


# ---------------------------------------------------------------------------
# Parameter names are per MODULE, not one global union
# ---------------------------------------------------------------------------

def test_flags_param_on_wrong_module(tmp_path):
    d = make_skill(tmp_path, (
        "```bash\ncurl 'https://en.wikipedia.org/w/api.php?action=parse"
        "&page=Foo&iiurlwidth=800&format=json'\n```\n"))
    problems = scan(d / "SKILL.md")
    assert any("unknown Action API parameter 'iiurlwidth'" in p
               and "action=parse" in p for p in problems), problems


def test_accepts_same_param_on_its_own_module(tmp_path):
    d = make_skill(tmp_path, (
        "```bash\ncurl 'https://en.wikipedia.org/w/api.php?action=query"
        "&prop=imageinfo&titles=File:X.jpg&iiurlwidth=800&format=json'\n```\n"))
    assert scan(d / "SKILL.md") == []


def test_flags_value_on_wrong_module(tmp_path):
    """`prop` is a different enum on parse (wikitext) than on query (revisions)."""
    d = make_skill(tmp_path, (
        "```bash\ncurl 'https://en.wikipedia.org/w/api.php?action=parse"
        "&page=Foo&prop=revisions&format=json'\n```\n"))
    problems = scan(d / "SKILL.md")
    assert any("unknown parse prop=revisions" in p for p in problems), problems


def test_per_module_check_still_accepts_real_calls(tmp_path):
    d = make_skill(tmp_path, (
        "```bash\ncurl 'https://en.wikipedia.org/w/api.php?action=parse"
        "&page=Foo&prop=wikitext&format=json'\n```\n"
        "```bash\ncurl 'https://www.wikidata.org/w/api.php?action=wbgetentities"
        "&ids=Q42&props=labels|claims&format=json'\n```\n"
        "```bash\ncurl 'https://en.wikipedia.org/w/api.php?action=query"
        "&generator=prefixsearch&gpssearch=Albert&prop=info&format=json"
        "&formatversion=2'\n```\n"))
    assert scan(d / "SKILL.md") == []


# ---------------------------------------------------------------------------
# Dict-form calls (python / JSON literals, no api.php URL)
# ---------------------------------------------------------------------------

def test_flags_dict_form_bad_enum(tmp_path):
    d = make_skill(tmp_path, (
        "```python\nparams = {\n"
        "    \"action\": \"query\",\n"
        "    \"prop\": \"revisions\",\n"
        "    \"rvprop\": \"totallyfake\",\n"
        "    \"format\": \"json\",\n"
        "}\n```\n"))
    problems = scan(d / "SKILL.md")
    assert any("unknown value for rvprop: 'totallyfake'" in p
               for p in problems), problems


def test_flags_dict_form_in_python_file(tmp_path):
    d = make_skill(tmp_path, (
        "import requests\n"
        "def get(session, title):\n"
        "    return session.get('https://en.wikipedia.org/w/api.php', params={\n"
        "        'action': 'query',\n"
        "        'prop': 'revisions',\n"
        "        'rvprop': 'content|totallyfake',\n"
        "    })\n"), name="client.py")
    problems = scan(d / "client.py")
    assert any("unknown value for rvprop: 'totallyfake'" in p
               for p in problems), problems


def test_flags_dict_form_unknown_param_and_module(tmp_path):
    d = make_skill(tmp_path, (
        "```python\n"
        "a = {'action': 'query', 'titles': 'Foo', 'rvprops': 'content'}\n"
        "b = {'action': 'query', 'list': 'allpagges'}\n"
        "```\n"))
    problems = scan(d / "SKILL.md")
    assert any("unknown Action API parameter 'rvprops'" in p for p in problems)
    assert any("unknown query list=allpagges" in p for p in problems)


def test_dict_without_action_defaults_to_query(tmp_path):
    d = make_skill(tmp_path, (
        "```python\n"
        "params = {'list': 'search', 'srsearch': 'x', 'srwhat': 'bogus'}\n"
        "```\n"))
    problems = scan(d / "SKILL.md")
    assert any("unknown value for srwhat: 'bogus'" in p for p in problems)


def test_accepts_dict_form_real_call(tmp_path):
    d = make_skill(tmp_path, (
        "```python\n"
        "params = {\n"
        "    'action': 'query',\n"
        "    'titles': '|'.join(titles),   # accepts spaces too\n"
        "    'redirects': 1,               # follow page moves\n"
        "    'prop': 'pageprops',\n"
        "    'ppprop': 'wikibase_item',\n"
        "    'format': 'json',\n"
        "}\n"
        "other = {'action': 'query', 'meta': 'siteinfo', 'siprop': 'statistics'}\n"
        "```\n"))
    assert scan(d / "SKILL.md") == []


# ---------------------------------------------------------------------------
# Curl-form calls (request bodies without a query string)
# ---------------------------------------------------------------------------

def test_flags_curl_form_bad_enum(tmp_path):
    d = make_skill(tmp_path, (
        "#!/usr/bin/env bash\n"
        "curl -s -G \"$API\" \\\n"
        "  --data-urlencode \"action=query\" \\\n"
        "  --data-urlencode \"prop=revisions\" \\\n"
        "  --data-urlencode \"rvprop=totallyfake\" \\\n"
        "  --data-urlencode \"format=json\"\n"), name="check.sh")
    problems = scan(d / "check.sh")
    assert any("unknown value for rvprop: 'totallyfake'" in p
               for p in problems), problems


def test_flags_curl_d_form_bad_value(tmp_path):
    d = make_skill(tmp_path, (
        "```bash\n"
        "curl -s https://en.wikipedia.org/w/api.php \\\n"
        "  -d \"action=edit\" -d \"title=Sandbox\" -d \"format=jsonn\"\n"
        "```\n"))
    problems = scan(d / "SKILL.md")
    assert any("unknown value for format: 'jsonn'" in p for p in problems)


def test_flags_curl_form_unknown_param(tmp_path):
    d = make_skill(tmp_path, (
        "```bash\n"
        "curl -s \"${API}\" \\\n"
        "  --data-urlencode \"action=pagetriagelist\" \\\n"
        "  --data-urlencode \"showunreviewed=1\" \\\n"
        "  --data-urlencode \"noredirects=1\" \\\n"
        "  --data-urlencode \"format=json\"\n"
        "```\n"))
    problems = scan(d / "SKILL.md")
    assert any("unknown Action API parameter 'noredirects'" in p
               and "action=pagetriagelist" in p for p in problems), problems


def test_accepts_curl_form_real_call(tmp_path):
    d = make_skill(tmp_path, (
        "#!/usr/bin/env bash\n"
        "curl -s -G \"$API\" \\\n"
        "  --data-urlencode \"action=query\" \\\n"
        "  --data-urlencode \"titles=$INDEX\" \\\n"
        "  --data-urlencode \"prop=revisions\" \\\n"
        "  --data-urlencode \"rvprop=content\" \\\n"
        "  --data-urlencode \"rvslots=main\" \\\n"
        "  --data-urlencode \"format=json\"\n"), name="ok.sh")
    assert scan(d / "ok.sh") == []


# ---------------------------------------------------------------------------
# Documented leniency: no false positives on these shapes
# ---------------------------------------------------------------------------

def test_boolean_param_accepts_one(tmp_path):
    """`redirects=1` is how every MediaWiki client spells it."""
    d = make_skill(tmp_path, (
        "```bash\ncurl 'https://en.wikipedia.org/w/api.php?action=query"
        "&titles=Albert+Einstein&redirects=1&format=json'\n```\n"))
    assert scan(d / "SKILL.md") == []


def test_action_raw_dict_is_index_php_not_api(tmp_path):
    d = make_skill(tmp_path, (
        "```python\nr = session.get('https://en.wikipedia.org/w/index.php',\n"
        "                 params={'title': title, 'action': 'raw'})\n```\n"))
    assert scan(d / "SKILL.md") == []


def test_action_raw_in_api_php_url_is_still_flagged(tmp_path):
    d = make_skill(tmp_path, (
        "```bash\ncurl 'https://en.wikipedia.org/w/api.php?action=raw&title=X'\n"
        "```\n"))
    assert any("unknown action=raw" in p for p in scan(d / "SKILL.md"))


def test_nested_payload_keys_are_not_parameters(tmp_path):
    d = make_skill(tmp_path, (
        "```python\n"
        "params = {\n"
        "    'action': 'wbcreateclaim',\n"
        "    'entity': 'M12345',\n"
        "    'property': 'P180',\n"
        "    'value': json.dumps({'id': 'Q42'}),\n"
        "    'token': csrf_token,\n"
        "    'format': 'json',\n"
        "}\n```\n"))
    assert scan(d / "SKILL.md") == []


def test_non_api_mapping_is_not_a_call(tmp_path):
    d = make_skill(tmp_path, (
        "```python\n"
        "HOSTS = {\"commons\": \"commons.wikimedia.org\", "
        "\"meta\": \"meta.wikimedia.org\", \"wikidata\": \"www.wikidata.org\"}\n"
        "```\n"))
    assert scan(d / "SKILL.md") == []


def test_bad_example_call_is_skipped(tmp_path):
    d = make_skill(tmp_path, (
        "```python\n"
        "# ❌ BAD\n"
        "data = api_call(token, {\"action\": \"query\", \"list\": \"users\",\n"
        "                        \"ususers\": username, \"usprop\": \"all\"})\n"
        "```\n"))
    assert scan(d / "SKILL.md") == []


def test_templated_values_are_skipped(tmp_path):
    d = make_skill(tmp_path, (
        "```bash\ncurl \"https://en.wikipedia.org/w/api.php?action=query"
        "&prop=revisions&rvprop=$RVPROP&format={{FORMAT}}\"\n```\n"))
    assert scan(d / "SKILL.md") == []


def test_unknown_action_still_flagged(tmp_path):
    d = make_skill(tmp_path, (
        "```bash\ncurl 'https://en.wikipedia.org/w/api.php?action=querry&format=json'\n"
        "```\n"))
    assert any("unknown action=querry" in p for p in scan(d / "SKILL.md"))
