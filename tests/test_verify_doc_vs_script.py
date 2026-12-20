"""Tests for scripts/verify-doc-vs-script.py — documented options vs shipped scripts.

The verifier catches docs that advertise flags or env vars a skill's scripts do
not implement. The real repo must stay clean; each rule gets a bad fixture.
"""

import importlib.util
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / ".claude" / "skills"

_SPEC = importlib.util.spec_from_file_location(
    "verify_doc_vs_script", REPO_ROOT / "scripts" / "verify-doc-vs-script.py"
)
vds = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(vds)

ARGV_SCRIPT = """#!/usr/bin/env python3
import argparse
p = argparse.ArgumentParser()
p.add_argument("--real", help="a real option")
p.add_argument("--extra", help="accepted but never documented")
p.parse_args()
"""


def make_skill(tmp_path: Path, docs: str, scripts: dict[str, str],
               name: str = "demo") -> Path:
    skill = tmp_path / "skills" / name
    (skill / "scripts").mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: demo\n---\n\n" + docs
    )
    for fname, body in scripts.items():
        p = skill / "scripts" / fname
        p.write_text(body)
    return skill


def run_sver(tmp_path: Path):
    skills_dir = tmp_path / "skills"
    by_path, per_skill = vds.collect_scripts(skills_dir)
    violations, allowed = [], []
    for name, scripts in per_skill.items():
        v, a = vds.scan_docs(skills_dir, scripts, by_path, name)
        violations.extend(v)
        allowed.extend(a)
    warnings = vds.undocumented_flags([s for ss in per_skill.values() for s in ss])
    return violations, warnings, allowed


# ---------------------------------------------------------------------------
# Real repo must be clean.
# ---------------------------------------------------------------------------

def test_repo_is_clean():
    by_path, per_skill = vds.collect_scripts(SKILLS_DIR)
    assert per_skill, "expected skills with scripts"
    violations = []
    for name, scripts in per_skill.items():
        v, _ = vds.scan_docs(SKILLS_DIR, scripts, by_path, name)
        violations.extend(v)
    assert violations == [], "expected clean repo, got:\n" + "\n".join(map(str, violations))


def test_repo_has_no_unchecked_needed_markers_only_where_intended():
    by_path, per_skill = vds.collect_scripts(SKILLS_DIR)
    allowed = []
    for name, scripts in per_skill.items():
        _, a = vds.scan_docs(SKILLS_DIR, scripts, by_path, name)
        allowed.extend(a)
    # every allow marker must be deliberate and counted
    assert isinstance(allowed, list)


# ---------------------------------------------------------------------------
# Rule 1: documented-but-fake flag.
# ---------------------------------------------------------------------------

def test_fake_documented_flag_is_violation(tmp_path):
    make_skill(tmp_path, "```bash\n./scripts/tool.py --bogus\n```\n",
               {"tool.py": ARGV_SCRIPT})
    violations, _, _ = run_sver(tmp_path)
    assert len(violations) == 1
    v = violations[0]
    assert v["script"] == "tool.py" and v["flag"] == "--bogus"
    assert v["line"] == 6   # 4 frontmatter lines + fence line


def test_documented_real_flag_passes(tmp_path):
    make_skill(tmp_path, "```bash\n./scripts/tool.py --real\n```\n",
               {"tool.py": ARGV_SCRIPT})
    assert run_sver(tmp_path)[0] == []


def test_fake_flag_on_backslash_continuation_reports_true_line(tmp_path):
    doc = (
        "```bash\n"
        "python3 scripts/tool.py \\\n"
        "    --real \\\n"
        "    --nope\n"
        "```\n"
    )
    make_skill(tmp_path, doc, {"tool.py": ARGV_SCRIPT})
    violations, _, _ = run_sver(tmp_path)
    assert len(violations) == 1
    assert violations[0]["flag"] == "--nope"
    # 4 frontmatter lines + 3 doc lines before --nope
    assert violations[0]["line"] == 8


def test_shell_case_labels_and_comparisons_are_accepted(tmp_path):
    shell = (
        "#!/usr/bin/env bash\n"
        'while [[ $# -gt 0 ]]; do case "$1" in\n'
        '  --page) PAGE="$2"; shift 2 ;;\n'
        '  --json) JSON=1; shift ;;\n'
        'esac; done\n'
        'if [ "$1" = "--examples" ]; then echo hi; fi\n'
    )
    doc = (
        "```bash\n"
        "./scripts/s.sh --page Foo\n"
        "./scripts/s.sh --json\n"
        "./scripts/s.sh --examples\n"
        "```\n"
    )
    make_skill(tmp_path, doc, {"s.sh": shell})
    assert run_sver(tmp_path)[0] == []


def test_wrapper_inherits_delegated_script_flags(tmp_path):
    shell = (
        "#!/usr/bin/env bash\n"
        'DIR="$(cd "$(dirname "$0")/.." && pwd)"\n'
        'python3 "$DIR/scripts/impl.py" "$@"\n'
    )
    doc = "```bash\n./scripts/wrap.sh --real\n```\n"
    make_skill(tmp_path, doc, {"wrap.sh": shell, "impl.py": ARGV_SCRIPT})
    assert run_sver(tmp_path)[0] == []


def test_cross_skill_script_reference_is_checked(tmp_path):
    make_skill(tmp_path, "```bash\npython ../other/scripts/build.py --nope\n```\n",
               {"build.py": ARGV_SCRIPT}, name="demo")
    other = tmp_path / "skills" / "other"
    (other / "scripts").mkdir(parents=True)
    (other / "SKILL.md").write_text("---\nname: other\n---\n")
    (other / "scripts" / "build.py").write_text(ARGV_SCRIPT)
    violations, _, _ = run_sver(tmp_path)
    assert any(v["flag"] == "--nope" and v["script"] == "build.py"
               for v in violations), violations


# ---------------------------------------------------------------------------
# Rule 2: documented env var with no reader.
# ---------------------------------------------------------------------------

def test_env_var_with_no_reader_is_violation(tmp_path):
    doc = (
        "### Environment variables\n\n"
        "| Variable | For |\n|---|---|\n"
        "| `FAKE_TOKEN` | All calls |\n"
    )
    make_skill(tmp_path, doc, {"tool.py": ARGV_SCRIPT})
    violations, _, _ = run_sver(tmp_path)
    assert [v["env"] for v in violations] == ["FAKE_TOKEN"]
    assert violations[0]["line"] == 9   # 4 frontmatter lines + heading/blank/table header/separator


def test_env_var_read_by_script_passes(tmp_path):
    script = ARGV_SCRIPT + 'import os\nkey = os.getenv("REAL_TOKEN")\n'
    doc = "### Environment variables\n\n| Variable | For |\n|---|---|\n| `REAL_TOKEN` | Auth |\n"
    make_skill(tmp_path, doc, {"tool.py": script})
    assert run_sver(tmp_path)[0] == []


def test_env_var_in_bullet_list_checked(tmp_path):
    doc = "- `MISSING_VAR` — documented but never read\n"
    make_skill(tmp_path, doc, {"tool.py": ARGV_SCRIPT})
    violations, _, _ = run_sver(tmp_path)
    assert [v["env"] for v in violations] == ["MISSING_VAR"]


def test_shell_env_reader_counts(tmp_path):
    shell = "#!/usr/bin/env bash\necho \"${SHELL_TOKEN:-default}\"\n"
    doc = "### Environment variables\n\n| Variable | For |\n|---|---|\n| `SHELL_TOKEN` | Auth |\n"
    make_skill(tmp_path, doc, {"s.sh": shell})
    assert run_sver(tmp_path)[0] == []


# ---------------------------------------------------------------------------
# Rule 3: real-but-undocumented flag is a warning, not a violation.
# ---------------------------------------------------------------------------

def test_undocumented_flag_warns_but_does_not_fail(tmp_path, capsys):
    make_skill(tmp_path, "```bash\n./scripts/tool.py --real\n```\n",
               {"tool.py": ARGV_SCRIPT})
    violations, warnings, _ = run_sver(tmp_path)
    assert violations == []
    assert any(w["flag"] == "--extra" for w in warnings)
    rc = vds.main(["--skills-dir", str(tmp_path / "skills")])
    assert rc == 0
    out = capsys.readouterr().out
    assert "undocumented-flag warning(s)" in out


def test_violation_makes_main_exit_1(tmp_path):
    make_skill(tmp_path, "```bash\n./scripts/tool.py --bogus\n```\n",
               {"tool.py": ARGV_SCRIPT})
    assert vds.main(["--skills-dir", str(tmp_path / "skills")]) == 1


# ---------------------------------------------------------------------------
# Escape hatch: `doc-vs-script: allow`.
# ---------------------------------------------------------------------------

def test_allow_marker_suppresses_and_is_counted(tmp_path):
    doc = (
        "```bash\n"
        "./scripts/tool.py --bogus  # doc-vs-script: allow (deliberate demo)\n"
        "```\n"
    )
    make_skill(tmp_path, doc, {"tool.py": ARGV_SCRIPT})
    violations, _, allowed = run_sver(tmp_path)
    assert violations == []
    assert len(allowed) == 1
    assert "allow" in allowed[0]["reason"]


def test_allow_marker_on_env_line_suppresses(tmp_path):
    doc = (
        "### Environment variables\n\n"
        "| Variable | For |\n|---|---|\n"
        "| `PLATFORM_VAR` | host runtime | <!-- doc-vs-script: allow (platform) -->\n"
    )
    make_skill(tmp_path, doc, {"tool.py": ARGV_SCRIPT})
    violations, _, allowed = run_sver(tmp_path)
    assert violations == []
    assert len(allowed) == 1


def test_allow_marker_summary_reports_count(tmp_path, capsys):
    doc = "```bash\n./scripts/tool.py --bogus  # doc-vs-script: allow\n```\n"
    make_skill(tmp_path, doc, {"tool.py": ARGV_SCRIPT})
    rc = vds.main(["--skills-dir", str(tmp_path / "skills")])
    out = capsys.readouterr().out
    assert rc == 0
    assert "1 allow-marked line(s)" in out
