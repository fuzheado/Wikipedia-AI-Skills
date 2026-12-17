"""Tests for the skill verification suite (verify-freshness, verify-links,
verify-api, verify-snippets). The command verifier has its own test file.

Every verifier must:
  1. pass on the real repo (no false positives), and
  2. flag its target bug class (no false negatives).
"""

import importlib.util
import json
import subprocess
import datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS = REPO_ROOT / ".claude" / "skills"
SCRIPTS = REPO_ROOT / "scripts"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


freshness = load("verify-freshness")
links = load("verify-links")
api = load("verify-api")
snippets = load("verify-snippets")
mul = load("verify-mul-labels")
url_registry = load("refresh-url-registry")


def make_skill(tmp_path: Path, content: str) -> Path:
    d = tmp_path / "skills" / "test-skill"
    d.mkdir(parents=True)
    f = d / "SKILL.md"
    f.write_text(content)
    return d


def init_repo(path: Path) -> None:
    """Make `path` a git repo, or skip when git is unavailable."""
    try:
        subprocess.run(["git", "init", "-q"], cwd=path, check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):  # pragma: no cover
        pytest.skip("git is unavailable")


# ---------------------------------------------------------------------------
# verify-freshness
# ---------------------------------------------------------------------------

def test_freshness_ok(tmp_path):
    d = make_skill(tmp_path, "---\nname: test\nlast_verified: 2026-08-08\n---\n")
    assert freshness.check_skill(d / "SKILL.md", 365) == []


def test_freshness_missing(tmp_path):
    d = make_skill(tmp_path, "---\nname: test\n---\n")
    assert freshness.check_skill(d / "SKILL.md", 365)


def test_freshness_stale(tmp_path):
    d = make_skill(tmp_path, "---\nname: test\nlast_verified: 2020-01-01\n---\n")
    assert freshness.check_skill(d / "SKILL.md", 365)


def test_freshness_future(tmp_path):
    d = make_skill(tmp_path, "---\nname: test\nlast_verified: 2099-01-01\n---\n")
    assert freshness.check_skill(d / "SKILL.md", 365)


# ---------------------------------------------------------------------------
# verify-links (structural, no registry)
# ---------------------------------------------------------------------------

def test_links_depends_on_missing(tmp_path):
    d = make_skill(tmp_path, "---\nname: test\ndepends_on: [no-such-skill]\n---\n")
    problems = links.scan_file(d / "SKILL.md", SKILLS, None)
    assert any("depends_on" in p for p in problems)


def test_links_broken_local_ref(tmp_path):
    d = make_skill(tmp_path, "See [ref](references/missing.md)\n")
    problems = links.scan_file(d / "SKILL.md", SKILLS, None)
    assert any("broken local reference" in p for p in problems)


def test_links_broken_inline_code_reference(tmp_path):
    """Issue #121: docs also cite shippable files as inline code (`scripts/foo.sh`),
    which reads as a path an agent can open — so a missing one must fail even
    though it is not a markdown link."""
    d = make_skill(tmp_path, "Run `scripts/missing.sh` to check status.\n")
    problems = links.scan_file(d / "SKILL.md", tmp_path / "skills", None)
    assert any("broken local reference -> scripts/missing.sh" in p for p in problems)


def test_links_inline_code_reference_resolves(tmp_path):
    """A cited inline-code path passes when it resolves against the skill dir,
    another skill (.claude/skills/<skill>/...), or the repo root."""
    skills_dir = tmp_path / "skills"
    d = skills_dir / "test-skill"
    (d / "scripts").mkdir(parents=True)
    (d / "scripts" / "real.sh").write_text("#!/bin/sh\n")
    (skills_dir / "other-skill" / "references").mkdir(parents=True)
    (skills_dir / "other-skill" / "references" / "doc.md").write_text("# doc\n")
    (d / "SKILL.md").write_text(
        "---\nname: test-skill\n---\n"
        "Run `scripts/real.sh`, see `../other-skill/references/doc.md`\n"
        "and the repo-root `scripts/verify-links.py`.\n")
    problems = links.scan_file(d / "SKILL.md", skills_dir, None)
    assert not any("broken local reference" in p for p in problems)


def test_links_markdown_link_shapes_resolve(tmp_path):
    """./, sibling files, directories and #anchor targets are real link shapes
    that the old pattern missed (it allowed one ../ and no fragment)."""
    skills_dir = tmp_path / "skills"
    d = skills_dir / "test-skill"
    (d / "references").mkdir(parents=True)
    (d / "references" / "doc.md").write_text("# Doc\n")
    (d / "sibling.md").write_text("# s\n")
    (skills_dir / "other").mkdir(parents=True)
    (skills_dir / "other" / "SKILL.md").write_text("---\nname: other\n---\n")
    (d / "SKILL.md").write_text(
        "---\nname: test-skill\n---\n"
        "See [a](./references/doc.md), [b](../other/SKILL.md), [c](sibling.md),\n"
        "[d](references/) and [e](../other/SKILL.md#anchor).\n")
    problems = links.scan_file(d / "SKILL.md", skills_dir, None)
    assert not any("broken local reference" in p for p in problems)


def test_links_markdown_link_shapes_broken(tmp_path):
    skills_dir = tmp_path / "skills"
    d = skills_dir / "test-skill"
    (d / "references").mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: test-skill\n---\n"
        "See [a](./references/missing.md) and [b](../nope/SKILL.md).\n")
    problems = links.scan_file(d / "SKILL.md", skills_dir, None)
    assert sum("broken local reference" in p for p in problems) == 2


def test_links_inline_code_reference_any_extension(tmp_path):
    """Inline paths are matched at any extension or none — the point is the
    path, not the file type (sql/ps1/csv and extension-less dirs used to slip)."""
    skills_dir = tmp_path / "skills"
    d = skills_dir / "test-skill"
    (d / "scripts").mkdir(parents=True)
    (d / "scripts" / "ok.csv").write_text("a,b\n")
    (d / "assets" / "templates").mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: test-skill\n---\n"
        "Use `scripts/ok.csv`, `assets/templates/`, `scripts/missing.sql`\n"
        "and `scripts/missing.ps1`.\n")
    problems = links.scan_file(d / "SKILL.md", skills_dir, None)
    assert any("scripts/missing.sql" in p for p in problems)
    assert any("scripts/missing.ps1" in p for p in problems)
    assert not any("scripts/ok.csv" in p for p in problems)
    assert not any("assets/templates" in p for p in problems)


def test_links_ignores_code_blocks(tmp_path):
    """Fenced blocks are not link context: a Python regex like (\\w+) must not
    be read as a markdown link."""
    d = make_skill(tmp_path, "---\nname: test-skill\n---\n```python\nre.search(r'(\\w+)', s)\n```\n")
    problems = links.scan_file(d / "SKILL.md", tmp_path / "skills", None)
    assert not any("broken local reference" in p for p in problems)


def test_links_repo_is_clean():
    problems = []
    for f in sorted(SKILLS.rglob("*.md")):
        problems.extend(links.scan_file(f, SKILLS, None))
    assert problems == [], "\n".join(problems)


def test_links_url_registry_flags_unlisted(tmp_path):
    d = make_skill(tmp_path, "See https://tools-static.test-registry.org/thing\n")
    problems = links.scan_file(d / "SKILL.md", SKILLS, {})
    assert any("not in url-registry" in p for p in problems)


def test_links_url_registry_flags_http_error(tmp_path):
    d = make_skill(tmp_path, "See https://tools-static.test-registry.org/thing\n")
    problems = links.scan_file(d / "SKILL.md", SKILLS,
                               {"urls": {"https://tools-static.test-registry.org/thing": 404}})
    assert any("status 404" in p for p in problems)


def test_links_url_registry_ok(tmp_path):
    d = make_skill(tmp_path, "See https://tools-static.test-registry.org/thing\n")
    problems = links.scan_file(d / "SKILL.md", SKILLS,
                               {"urls": {"https://tools-static.test-registry.org/thing": 200}})
    assert problems == []


def test_links_templated_urls_skipped(tmp_path):
    d = make_skill(tmp_path, "See https://{lang}.wikipedia.org and https://...\n")
    problems = links.scan_file(d / "SKILL.md", SKILLS, {})
    assert problems == []


def test_links_url_registry_flags_status_zero_without_exception(tmp_path):
    d = make_skill(tmp_path, "See https://tools-static.test-registry.org/timeout\n")
    problems = links.scan_file(
        d / "SKILL.md",
        SKILLS,
        {"urls": {"https://tools-static.test-registry.org/timeout": 0}},
    )
    assert any("status 0 has no registry exception" in p for p in problems)


def test_links_url_registry_allows_status_zero_with_exception(tmp_path, capsys):
    url = "https://tools-static.test-registry.org/timeout"
    d = make_skill(tmp_path, f"See {url}\n")
    problems = links.scan_file(
        d / "SKILL.md",
        SKILLS,
        {"urls": {url: 0},
         "exceptions": {url: {"classification": "network_unverified",
                              "allow_reason": "timeout during scheduled check"}}},
    )
    captured = capsys.readouterr()
    assert problems == []
    assert "allowed by registry exception" in captured.err
    assert "network_unverified" in captured.err


def test_links_url_registry_warns_but_allows_unverifiable_statuses(tmp_path, capsys):
    for status in (401, 403, 405, 422, 500, 503):
        url = f"https://tools-static.test-registry.org/status-{status}"
        d = make_skill(tmp_path / str(status), f"See {url}\n")
        problems = links.scan_file(
            d / "SKILL.md",
            SKILLS,
            {"urls": {url: status},
             "exceptions": {url: {"classification": "test_exception",
                                  "allow_reason": "exercise warning-only policy"}}},
        )
        assert problems == []
    captured = capsys.readouterr()
    assert "URL status 401" in captured.err
    assert "URL status 503" in captured.err


def test_links_main_scans_markdown_assets(tmp_path, capsys):
    skills_dir = tmp_path / "skills"
    asset_dir = skills_dir / "test-skill" / "assets"
    asset_dir.mkdir(parents=True)
    (skills_dir / "test-skill" / "SKILL.md").write_text("---\nname: test-skill\n---\n")
    (asset_dir / "example.md").write_text("See https://tools-static.test-registry.org/asset-gap\n")
    registry = tmp_path / "url-registry.json"
    registry.write_text(json.dumps({"urls": {}}))

    code = links.main(["--skills-dir", str(skills_dir), "--url-registry", str(registry)])
    captured = capsys.readouterr()
    assert code == 1
    assert "assets/example.md" in captured.out
    assert "not in url-registry" in captured.out




def test_links_url_registry_flags_unclassified_unverifiable_status(tmp_path):
    d = make_skill(tmp_path, "See https://tools-static.test-registry.org/forbidden\n")
    problems = links.scan_file(
        d / "SKILL.md",
        SKILLS,
        {"urls": {"https://tools-static.test-registry.org/forbidden": 403}},
    )
    assert any("status 403 has no registry exception" in p for p in problems)


def test_links_registry_freshness_flags_stale_url():
    registry = {
        "generated_at": "2026-10-01T00:00:00Z",
        "urls": {"https://tools-static.test-registry.org/ok": 200},
        "checked_at": {"https://tools-static.test-registry.org/ok": "2020-01-01T00:00:00Z"},
    }
    problems = links.registry_freshness_problems(registry, max_age_days=90)
    assert any("checked_at" in p and "tools-static" in p for p in problems)


def test_links_registry_freshness_skips_static_classifications():
    registry = {
        "generated_at": "2026-10-01T00:00:00Z",
        "urls": {"https://example.com": -1},
        "checked_at": {},
    }
    assert links.registry_freshness_problems(registry, max_age_days=90) == []


def test_links_default_max_age_covers_the_weekly_refresh_lag(tmp_path, capsys):
    """verify-links' default window is the refresh's 90-day window plus its weekly
    cadence (97). Without the slack, an entry that crosses 90 days just after a
    refresh run made main red until the next run (2026-12-15: 26 entries at
    91-96 days). Staleness must still fail once it is genuinely past the window."""
    skills_dir = tmp_path / "skills"
    (skills_dir / "test-skill").mkdir(parents=True)
    (skills_dir / "test-skill" / "SKILL.md").write_text("---\nname: test-skill\n---\n")
    now = datetime.datetime.now(datetime.timezone.utc)

    def run(age_days):
        ts = (now - datetime.timedelta(days=age_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        registry = tmp_path / f"registry-{age_days}.json"
        registry.write_text(json.dumps({
            "generated_at": ts,
            "urls": {"https://lag.test/": 200},
            "checked_at": {"https://lag.test/": ts},
        }))
        return links.main(["--skills-dir", str(skills_dir),
                           "--url-registry", str(registry)])

    assert run(96) == 0   # inside the weekly lag window
    assert run(98) == 1   # past it: staleness still cannot accumulate



def test_url_registry_exception_for_status_zero_eventstream():
    exc = url_registry.exception_for("https://stream.wikimedia.org/v2/stream/recentchange", 0)
    assert exc["classification"] == "eventstream_sse"
    assert "Server-sent" in exc["allow_reason"]


def test_url_registry_exception_for_auth_and_method_statuses():
    assert url_registry.exception_for("https://example.test/private", 401)["classification"] == "auth_required"
    assert url_registry.exception_for("https://example.test/submit", 405)["classification"] == "method_specific"
    assert url_registry.exception_for("https://example.test/api", 422)["classification"] == "requires_parameters"


def test_url_registry_exception_for_accept_header_status():
    """406 added 2026-10-14: the hosted Wikidata MCP endpoint answers a bare GET with
    406 because it negotiates `Accept: application/json, text/event-stream`. Without this
    the stricter verifier would report a live, working endpoint as a dead link."""
    exc = url_registry.exception_for("https://wd-mcp.wmcloud.org/mcp/", 406)
    assert exc["classification"] == "accept_header_required"
    assert exc["allow_reason"].strip()


def test_url_registry_exception_for_dead_links_is_none():
    """404/410 must stay unexcepted: a dead link is fixed, not classified away."""
    assert url_registry.exception_for("https://example.test/gone", 404) is None


def test_url_registry_classifies_wiki_shortener_placeholders():
    """`w.wiki/CODE` is a literal "put a code here" placeholder and
    `w.wiki/api.php` is a hypothetical in the "there is no API" note — both 404 by
    construction. Real shortlinks must still be probed."""
    assert url_registry.classify("https://w.wiki/CODE") == -1
    assert url_registry.classify("https://w.wiki/api.php?action=query") == -1
    assert url_registry.classify("https://w.wiki/TR9R") is None


def test_url_registry_exception_for_sdk_base_url_404():
    """An OpenAI-compatible base_url is a prefix, not an endpoint: the client
    appends /chat/completions, so the bare prefix 404s while the model is healthy."""
    base = "https://api.wikimedia.org/service/lw/inference/v1/models/llm-qwen3-14b/openai/v1"
    exc = url_registry.exception_for(base, 404)
    assert exc is not None and exc["classification"] == "base_url"
    # anything past the prefix is a real path, so a 404 there stays a dead link
    assert url_registry.exception_for(base + "/chat/completions/x", 404) is None


def test_url_registry_prunes_uncollected_urls():
    """A URL dropped from the docs can never be re-probed, so it would only age
    into a freshness failure that no refresh can repair; the refresh prunes it."""
    registry = {
        "urls": {"https://kept.test/": 200, "https://dropped.test/": 404},
        "checked_at": {"https://kept.test/": "2026-01-01T00:00:00Z",
                       "https://dropped.test/": "2026-01-01T00:00:00Z"},
        "exceptions": {},
    }
    dropped = url_registry.prune_uncollected(registry, {"https://kept.test/"})
    assert dropped == 1
    assert set(registry["urls"]) == {"https://kept.test/"}
    assert set(registry["checked_at"]) == {"https://kept.test/"}


def test_url_registry_has_no_orphan_checked_at():
    """`urls` and `checked_at` must track each other exactly. An entry in only one
    of them is either a URL that can never be re-probed or a pruned entry that got
    resurrected from a stale copy — both age into an unrepairable freshness failure."""
    registry = json.loads((REPO_ROOT / "scripts" / "url-registry.json").read_text())
    assert set(registry["urls"]) == set(registry["checked_at"])
    assert url_registry.exception_for("https://example.test/gone", 410) is None


def test_url_registry_rebuild_exceptions_records_reviewable_reasons():
    registry = {"urls": {
        "https://stream.wikimedia.org/v2/stream/recentchange": 0,
        "https://example.test/private": 401,
        "https://ok.example.test/": 200,
    }}
    url_registry.rebuild_exceptions(registry)
    assert registry["exceptions"]["https://stream.wikimedia.org/v2/stream/recentchange"]["classification"] == "eventstream_sse"
    assert registry["exceptions"]["https://example.test/private"]["allow_reason"]
    assert "https://ok.example.test/" not in registry["exceptions"]

# ---------------------------------------------------------------------------
# verify-api
# ---------------------------------------------------------------------------

SURFACE = json.loads((SCRIPTS / "api-surface.json").read_text())


def test_api_repo_is_clean():
    problems = []
    for f in sorted(SKILLS.rglob("*.md")):
        problems.extend(api.scan_file(f, SURFACE))
    assert problems == [], "\n".join(problems)


@pytest.mark.parametrize("url", [
    "https://en.wikipedia.org/w/api.php?action=querry&format=json",
    "https://en.wikipedia.org/w/api.php?action=query&prop=revisons&format=json",
    "https://en.wikipedia.org/w/api.php?action=query&list=allpagges&format=json",
    "https://en.wikipedia.org/w/api.php?action=query&meta=siteifno&format=json",
    "https://en.wikipedia.org/w/api.php?action=templatestyles&modules=x&format=json",
])
def test_api_flags_hallucinations(tmp_path, url):
    d = make_skill(tmp_path, f"```bash\ncurl '{url}'\n```\n")
    assert api.scan_file(d / "SKILL.md", SURFACE), f"should flag: {url}"


@pytest.mark.parametrize("url", [
    "https://en.wikipedia.org/w/api.php?action=query&prop=revisions&format=json",
    "https://en.wikipedia.org/w/api.php?action=query&meta=siteinfo&format=json",
    "https://en.wikipedia.org/w/api.php?action=parse&prop=wikitext&format=json",
    "https://www.wikidata.org/w/api.php?action=wbgetentities&ids=Q42&format=json",
    "https://commons.wikimedia.org/w/api.php?action=query&prop=imageinfo&format=json",
])
def test_api_accepts_real_calls(tmp_path, url):
    d = make_skill(tmp_path, f"```bash\ncurl '{url}'\n```\n")
    assert api.scan_file(d / "SKILL.md", SURFACE) == [], f"should accept: {url}"


def test_api_flags_unknown_parameter_name(tmp_path):
    url = "https://en.wikipedia.org/w/api.php?action=query&titles=Foo&rvprops=content&format=json"
    d = make_skill(tmp_path, f"```bash\ncurl '{url}'\n```\n")
    problems = api.scan_file(d / "SKILL.md", SURFACE)
    assert any("unknown Action API parameter" in p for p in problems)


def test_api_accepts_known_parameter_names(tmp_path):
    url = ("https://en.wikipedia.org/w/api.php?action=query&titles=Foo"
           "&rvprop=content&formatversion=2&format=json")
    d = make_skill(tmp_path, f"```bash\ncurl '{url}'\n```\n")
    assert api.scan_file(d / "SKILL.md", SURFACE) == []


def test_api_accepts_generator_parameters(tmp_path):
    url = ("https://en.wikipedia.org/w/api.php?action=query&generator=prefixsearch"
           "&gpssearch=Albert&prop=info&format=json")
    d = make_skill(tmp_path, f"```bash\ncurl '{url}'\n```\n")
    assert api.scan_file(d / "SKILL.md", SURFACE) == []


# ---------------------------------------------------------------------------
# verify-snippets
# ---------------------------------------------------------------------------

def test_snippets_repo_is_clean():
    problems = []
    for f in sorted(SKILLS.rglob("*.md")):
        problems.extend(snippets.scan_file(f))
    assert problems == [], "\n".join(str(p) for p in problems)


def test_snippets_flags_broken_python(tmp_path):
    d = make_skill(tmp_path, "```python\ndef main():\n  print('x'\n```\n")
    assert snippets.scan_file(d / "SKILL.md")


def test_snippets_flags_broken_bash(tmp_path):
    d = make_skill(tmp_path, "```bash\necho 'unclosed\n```\n")
    assert snippets.scan_file(d / "SKILL.md")


def test_snippets_flags_broken_json(tmp_path):
    d = make_skill(tmp_path, "```json\n{\"a\": 1,}\n```\n")
    assert snippets.scan_file(d / "SKILL.md")


def test_snippets_skips_placeholders(tmp_path):
    d = make_skill(tmp_path, "```bash\nssh <user>@login.toolforge.org\n```\n")
    assert snippets.scan_file(d / "SKILL.md") == []


def test_snippets_skips_annotated_json(tmp_path):
    d = make_skill(tmp_path, "```json\n{ \"a\": 1,  # annotated\n}\n```\n")
    assert snippets.scan_file(d / "SKILL.md") == []


# ---------------------------------------------------------------------------
# verify-mul-labels
# ---------------------------------------------------------------------------

def test_mul_flags_label_service_without_mul(tmp_path):
    d = make_skill(
        tmp_path,
        'SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }\n',
    )
    problems, _ = mul.scan_file(d / "SKILL.md", tmp_path / "skills")
    assert any("SPARQL label service without mul" in p for p in problems)


def test_mul_accepts_label_service_with_mul(tmp_path):
    d = make_skill(
        tmp_path,
        'bd:serviceParam wikibase:language "[AUTO_LANGUAGE],mul,en".\n',
    )
    problems, _ = mul.scan_file(d / "SKILL.md", tmp_path / "skills")
    assert problems == []


def test_mul_decodes_url_encoded_sparql(tmp_path):
    """The shell-script status check embeds a percent-encoded SPARQL query."""
    d = make_skill(tmp_path, 'query=...wikibase:language%20%22en%22...\n')
    problems, _ = mul.scan_file(d / "SKILL.md", tmp_path / "skills")
    assert any("SPARQL label service without mul" in p for p in problems)


def test_mul_flags_piped_languages_without_mul(tmp_path):
    d = make_skill(tmp_path, '"languages": "en|fr|de",\n')
    problems, _ = mul.scan_file(d / "SKILL.md", tmp_path / "skills")
    assert any("multi-language label request without mul" in p for p in problems)


def test_mul_ignores_bare_separator_literal(tmp_path):
    """`"|".join(langs)` is a separator, not a language list."""
    d = make_skill(tmp_path, '"languages": "|".join(langs),\n')
    problems, _ = mul.scan_file(d / "SKILL.md", tmp_path / "skills")
    assert problems == []


def test_mul_allow_marker_suppresses_negative_example(tmp_path):
    d = make_skill(
        tmp_path,
        'bd:serviceParam wikibase:language "en".  # verify-mul-labels: allow (demo)\n',
    )
    problems, marked = mul.scan_file(d / "SKILL.md", tmp_path / "skills")
    assert problems == []
    assert marked


def test_mul_repo_is_clean():
    problems = []
    for path in mul._iter_files(SKILLS):
        file_problems, _ = mul.scan_file(path, SKILLS)
        problems.extend(file_problems)
    problems.extend(mul.scan_label_readers(SKILLS))
    assert problems == [], "\n".join(problems)


def test_mul_flags_pinned_reader_without_default_handling(tmp_path):
    skills = tmp_path / "skills"
    for rel in mul.LABEL_READERS:
        p = skills / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("label = labels.get('en')\n")
    assert len(mul.scan_label_readers(skills)) == len(mul.LABEL_READERS)


def test_mul_accepts_pinned_reader_with_default_handling(tmp_path):
    skills = tmp_path / "skills"
    for rel in mul.LABEL_READERS:
        p = skills / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("label = labels.get('en') or labels.get('mul')\n")
    assert mul.scan_label_readers(skills) == []


def test_mul_pinned_readers_exist():
    assert mul.scan_label_readers(SKILLS) == []


# ---------------------------------------------------------------------------
# registry sanity
# ---------------------------------------------------------------------------

def test_command_registry_rejects_known_hallucinations():
    reg = json.loads((SCRIPTS / "command-registry.json").read_text())
    tf = reg["binaries"]["toolforge"]["subcommands"]
    assert "tools" not in tf and "env" not in tf and "db" not in tf
    assert "envvars" in tf and "build" in tf and "jobs" in tf
    assert {"create", "delete", "list", "quota", "show"} <= set(reg["binaries"]["toolforge"]["sub"]["envvars"])


def test_api_surface_rejects_known_hallucinations():
    assert "querry" not in SURFACE["action"]
    assert "templatestyles" not in SURFACE["action"]
    assert "revisons" not in SURFACE["query"]["prop"]
    assert "revisions" in SURFACE["query"]["prop"]
    assert "siteinfo" in SURFACE["query"]["meta"]
    assert "wikitext" in SURFACE["action_props"]["parse"]


# ---------------------------------------------------------------------------
# gitignored local artifacts must not decide the verdict
#
# Kept at the end of the file on purpose: these were originally inserted mid-file
# and rebased badly into a neighbouring function's body.
# ---------------------------------------------------------------------------

def test_gitignored_paths_flags_ignored_files(tmp_path):
    init_repo(tmp_path)
    (tmp_path / ".gitignore").write_text("scratch/\n")
    kept = tmp_path / "keep.md"
    kept.write_text("x")
    ignored = tmp_path / "scratch" / "out.md"
    ignored.parent.mkdir()
    ignored.write_text("x")
    got = links.gitignored_paths([kept, ignored])
    assert ignored.resolve() in got
    assert kept.resolve() not in got


def test_gitignored_paths_falls_back_outside_a_repo(tmp_path):
    """A bare skills tree with no repo must still be scannable, not silently empty."""
    f = tmp_path / "a.md"
    f.write_text("x")
    assert links.gitignored_paths([f]) == set()


def test_gitignored_paths_handles_empty_input(tmp_path):
    assert links.gitignored_paths([]) == set()


def test_main_skips_gitignored_markdown(tmp_path, capsys):
    """The real bug: an ignored eval artifact made local red where CI was green."""
    init_repo(tmp_path)
    (tmp_path / ".gitignore").write_text("assessment-workspace/\n")

    url = "https://tools-static.test-registry.org/gone"
    registry = tmp_path / "url-registry.json"
    registry.write_text(json.dumps({
        "generated_at": "2026-10-14T00:00:00Z",
        "urls": {url: 404},
        "checked_at": {url: "2026-10-14T00:00:00Z"},
    }))

    skills = tmp_path / "skills"
    tracked = skills / "keep" / "SKILL.md"
    tracked.parent.mkdir(parents=True)
    tracked.write_text(f"See {url}\n")
    ignored = skills / "scratch" / "assessment-workspace" / "report.md"
    ignored.parent.mkdir(parents=True)
    ignored.write_text(f"See {url}\n")

    rc = links.main(["--skills-dir", str(skills), "--url-registry", str(registry)])
    out = capsys.readouterr().out

    # The tracked file still fails; the ignored one is not scanned at all.
    assert rc == 1
    assert "keep/SKILL.md" in out
    assert "assessment-workspace" not in out


# ---------------------------------------------------------------------------
# verify-sparql-v2 (WDQS v1 -> v2 / QLever)
# ---------------------------------------------------------------------------

sparql_v2 = load("verify-sparql-v2")


def make_sparql_skill(tmp_path: Path, query: str) -> Path:
    d = tmp_path / "skills" / "sparql-skill"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: sparql-skill\nlast_verified: 2026-08-08\n---\n\n"
        "```sparql\n" + query + "\n```\n"
    )
    return tmp_path / "skills"


def test_sparql_v2_clean_on_real_repo():
    """No false positives on the skills tree as committed."""
    violations, checked = sparql_v2.scan(SKILLS)
    assert checked > 0, "expected the skills tree to contain SPARQL"
    assert violations == [], [f"{v['file']}:{v['line']} {v['rule']}" for v in violations]


def test_sparql_v2_flags_mwapi(tmp_path):
    skills = make_sparql_skill(tmp_path, "SELECT ?x WHERE { SERVICE wikibase:mwapi { ?x ?y ?z } }")
    violations, _ = sparql_v2.scan(skills)
    assert [v["rule"] for v in violations] == ["wikibase:mwapi"]


def test_sparql_v2_flags_silent_date_literal(tmp_path):
    """The dangerous class: matches on v1, returns 0 rows on v2, no error either side."""
    skills = make_sparql_skill(
        tmp_path, 'SELECT ?i WHERE { ?i wdt:P569 "1952-03-11"^^xsd:dateTime }')
    violations, _ = sparql_v2.scan(skills)
    assert [v["rule"] for v in violations] == ["non-SPARQL-1.1 date literal"]


def test_sparql_v2_accepts_sparql_11_date(tmp_path):
    skills = make_sparql_skill(
        tmp_path, 'SELECT ?i WHERE { ?i wdt:P569 "1952-03-11T00:00:00"^^xsd:date }')
    violations, _ = sparql_v2.scan(skills)
    assert violations == []


def test_sparql_v2_flags_gas_and_hints(tmp_path):
    skills = make_sparql_skill(
        tmp_path,
        "SELECT ?x WHERE { hint:Query hint:optimizer \"None\". SERVICE gas:service { ?x ?y ?z } }")
    rules = {v["rule"] for v in sparql_v2.scan(skills)[0]}
    assert "query hint" in rules and "GAS service" in rules


def test_sparql_v2_allow_marker_covers_whole_block(tmp_path):
    """A deliberate v1-only example stays legal, and only that block is excused."""
    d = tmp_path / "skills" / "sparql-skill"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: sparql-skill\nlast_verified: 2026-08-08\n---\n\n"
        "```sparql\n# sparql-v2-allow: kept for v1 readers\n"
        "SELECT ?x WHERE { SERVICE wikibase:mwapi { ?x ?y ?z } }\n```\n\n"
        "```sparql\nSELECT ?y WHERE { SERVICE wikibase:mwapi { ?y ?z ?w } }\n```\n"
    )
    violations, _ = sparql_v2.scan(tmp_path / "skills")
    assert len(violations) == 1, violations
    assert violations[0]["line"] > 10  # the unmarked block, not the excused one


def test_sparql_v2_prose_mentions_are_not_flagged(tmp_path):
    """Vocabulary in prose is fine; only queries are checked."""
    d = tmp_path / "skills" / "sparql-skill"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: sparql-skill\nlast_verified: 2026-08-08\n---\n\n"
        "Avoid `wikibase:mwapi` and `bd:sample`; they are Blazegraph-only.\n")
    violations, checked = sparql_v2.scan(tmp_path / "skills")
    assert violations == [] and checked == 0


def test_sparql_v2_json_output(tmp_path, capsys):
    skills = make_sparql_skill(tmp_path, "SELECT ?x WHERE { SERVICE wikibase:mwapi { ?x ?y ?z } }")
    assert sparql_v2.main(["--skills-dir", str(skills), "--json"]) == 1
    out = capsys.readouterr().out
    assert '"rule": "wikibase:mwapi"' in out


def test_snippets_flags_sql_style_comment_in_sparql(tmp_path):
    d = make_skill(tmp_path, "```sparql\n-- not a SPARQL comment\nSELECT ?item WHERE { ?item wdt:P31 wd:Q5 }\n```\n")
    problems = snippets.scan_file(d / "SKILL.md")
    assert any("SQL-style comment" in p["error"] for p in problems)


def test_snippets_flags_unclosed_sparql_brace(tmp_path):
    d = make_skill(tmp_path, "```sparql\nSELECT ?item WHERE {\n  ?item wdt:P31 wd:Q5 .\n```\n")
    problems = snippets.scan_file(d / "SKILL.md")
    assert any("unclosed" in p["error"] for p in problems)


def test_snippets_sparql_ignores_braces_in_strings_and_comments(tmp_path):
    d = make_skill(tmp_path, '```sparql\n# a comment with } and {\nSELECT ?item WHERE {\n'
                             '  ?item rdfs:label "x { y } # z"@en .\n}\n```\n')
    assert snippets.scan_file(d / "SKILL.md") == []


def test_snippets_skips_templated_sparql(tmp_path):
    d = make_skill(tmp_path, "```sparql\nSELECT ?item WHERE { ?item schema:isPartOf <https://{lang}.wikisource.org/> }\n```\n")
    assert snippets.scan_file(d / "SKILL.md") == []


# ---------------------------------------------------------------------------
# verify-python-syntax (a .py asset that does not compile)
# ---------------------------------------------------------------------------

py_syntax = load("verify-python-syntax")


def test_python_syntax_clean_on_real_repo():
    violations, checked, exempted = py_syntax.check(SKILLS)
    assert checked > 50, checked
    assert violations == [], violations
    assert len(exempted) == 2, exempted


def test_python_syntax_flags_indentation_error(tmp_path):
    d = tmp_path / "skills" / "demo"
    (d / "assets").mkdir(parents=True)
    (d / "assets" / "broken.py").write_text(
        "def f():\n    x = {\"a\": 1}\n        y = 2\n")
    violations, checked, _ = py_syntax.check(tmp_path / "skills")
    assert checked == 1
    assert [v["rule"] for v in violations] == ["IndentationError"]


def test_python_syntax_accepts_prose_template_exempt(tmp_path):
    d = tmp_path / "skills" / "toolforge-python" / "assets"
    d.mkdir(parents=True)
    (d / "cron-template.py").write_text("# prose template\n\nCopy this file.\n```bash\nx\n```\n")
    violations, checked, exempted = py_syntax.check(tmp_path / "skills")
    assert violations == [] and checked == 0
    assert exempted == ["toolforge-python/assets/cron-template.py"]


# ---------------------------------------------------------------------------
# verify-markdown-structure (duplicated block, unclosed fence, dead anchor)
# ---------------------------------------------------------------------------

md_struct = load("verify-markdown-structure")


def test_markdown_structure_clean_on_real_repo():
    violations, _, n = md_struct.scan(SKILLS)
    assert n > 100, n
    assert violations == [], [f"{v['file']}:{v['line']} {v['rule']}" for v in violations]


def _md(tmp_path, body):
    d = tmp_path / "skills" / "demo"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(body)
    return tmp_path / "skills"


def test_markdown_structure_flags_duplicated_block(tmp_path):
    block = "This paragraph was inserted twice by an eager patch. " * 12
    skills = _md(tmp_path, f"# Title\n\n{block}\n\n## Next\n\n{block}\n")
    violations, _, _ = md_struct.scan(skills)
    assert [v["rule"] for v in violations] == ["duplicated block"]


def test_markdown_structure_allows_marked_duplicate(tmp_path):
    block = "Deliberately repeated table row for two models. " * 12
    body = (f"# Title\n\n<!-- duplicate-ok: same table for two models -->\n{block}\n\n"
            f"## Next\n\n{block}\n")
    violations, _, _ = md_struct.scan(_md(tmp_path, body))
    assert violations == []


def test_markdown_structure_flags_unclosed_fence(tmp_path):
    skills = _md(tmp_path, "# Title\n\n```python\nprint(1)\n")
    violations, _, _ = md_struct.scan(skills)
    assert [v["rule"] for v in violations] == ["unclosed code fence"]


def test_markdown_structure_flags_dead_anchor(tmp_path):
    skills = _md(tmp_path, "# Title\n\n## Installation & Setup\n\nSee [setup](#installation-setup).\n")
    violations, _, _ = md_struct.scan(skills)
    assert [v["rule"] for v in violations] == ["dead anchor"]


def test_markdown_structure_accepts_github_double_hyphen(tmp_path):
    skills = _md(tmp_path, "# Title\n\n## Installation & Setup\n\nSee [setup](#installation--setup).\n")
    violations, _, _ = md_struct.scan(skills)
    assert violations == []
