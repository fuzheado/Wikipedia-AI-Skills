"""Tests for the Workstream E verifiers (verify-python-lint, verify-shell-lint,
verify-script-smoke).

Same contract as tests/test_verification_suite.py: every verifier must pass on
the real repo (no false positives) and flag its target bug class (no false
negatives). verify-python-lint needs `pyflakes`, which the test interpreter may
not have, so those tests drive the script through an interpreter that does
(`uv run --with pyflakes`); they skip only when neither is available.
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS = REPO_ROOT / ".claude" / "skills"
SCRIPTS = REPO_ROOT / "scripts"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


py_lint = load("verify-python-lint")
sh_lint = load("verify-shell-lint")
smoke = load("verify-script-smoke")


def make_py(tmp_path: Path, source: str, rel: str = "demo/assets/sample.py") -> Path:
    skills = tmp_path / "skills"
    p = skills / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(source, encoding="utf-8")
    return skills


def make_sh(tmp_path: Path, source: str, rel: str = "demo/scripts/sample.sh") -> Path:
    skills = tmp_path / "skills"
    p = skills / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(source, encoding="utf-8")
    return skills


# ---------------------------------------------------------------------------
# verify-python-lint (driven via a pyflakes-capable interpreter)
# ---------------------------------------------------------------------------

_LINT_CMD: list[str] | None = None


def lint_command() -> list[str]:
    """[interpreter..., script] for running verify-python-lint with pyflakes."""
    global _LINT_CMD
    if _LINT_CMD is not None:
        return _LINT_CMD
    script = str(SCRIPTS / "verify-python-lint.py")
    probe = subprocess.run([sys.executable, "-c", "import pyflakes"], capture_output=True)
    if probe.returncode == 0:
        _LINT_CMD = [sys.executable, script]
        return _LINT_CMD
    try:
        probe = subprocess.run(["uv", "run", "--with", "pyflakes", "python", "-c", "import pyflakes"],
                               capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("pyflakes is unavailable (install pyflakes to run these tests)")
    if probe.returncode != 0:
        pytest.skip("pyflakes is unavailable (install pyflakes to run these tests)")
    _LINT_CMD = ["uv", "run", "--with", "pyflakes", "python", script]
    return _LINT_CMD


def run_lint(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(lint_command() + list(args), capture_output=True,
                          text=True, timeout=300)


def test_python_lint_clean_on_real_repo():
    proc = run_lint("--skills-dir", str(SKILLS))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "0 violation(s)" in proc.stdout
    assert "F601=0, F821=0" in proc.stdout


def test_python_lint_flags_undefined_name(tmp_path):
    skills = make_py(tmp_path, "def f():\n    return missing_name\n")
    proc = run_lint("--skills-dir", str(skills))
    assert proc.returncode == 1
    assert "F821" in proc.stdout and "missing_name" in proc.stdout


def test_python_lint_flags_duplicate_dict_key(tmp_path):
    skills = make_py(tmp_path, 'MAP = {"a": 1, "b": 2, "a": 3}\n')
    proc = run_lint("--skills-dir", str(skills))
    assert proc.returncode == 1
    assert "F601" in proc.stdout and "'a'" in proc.stdout


def test_python_lint_allow_marker_suppresses_and_counts(tmp_path):
    source = (
        "# lint-allow: F601 (two variants kept on purpose)\n"
        'MAP = {"a": 1, "a": 2}\n'
        'OTHER = {"b": 1, "b": 2}\n'
    )
    skills = make_py(tmp_path, source)
    proc = run_lint("--skills-dir", str(skills), "--json")
    assert proc.returncode == 1, "the unmarked duplicate must still fail"
    data = json.loads(proc.stdout)
    # pyflakes reports a repeated key once per occurrence, hence two per pair.
    assert {v["code"] for v in data["violations"]} == {"F601"}
    assert {v["line"] for v in data["violations"]} == {3}
    assert {a["code"] for a in data["allow_marked"]} == {"F601"}
    assert {a["line"] for a in data["allow_marked"]} == {2}


def test_python_lint_allow_marker_accepts_trailing_comment(tmp_path):
    skills = make_py(tmp_path, 'MAP = {"a": 1, "a": 2}  # lint-allow\n')
    proc = run_lint("--skills-dir", str(skills), "--json")
    assert proc.returncode == 0, proc.stdout
    data = json.loads(proc.stdout)
    assert data["violations"] == [] and len(data["allow_marked"]) == 2


def test_python_lint_exempt_prose_template_skipped(tmp_path):
    skills = make_py(tmp_path, "prose template, not python\n```\nx\n```\n",
                     rel="toolforge-python/assets/cron-template.py")
    proc = run_lint("--skills-dir", str(skills), "--json")
    assert proc.returncode == 0, proc.stdout
    data = json.loads(proc.stdout)
    assert data["files_checked"] == 0
    assert data["exempt"] == ["toolforge-python/assets/cron-template.py"]


def test_python_lint_missing_pyflakes_exits_2():
    """A missing module must fail loudly (2), never look like a clean tree (0)."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc = subprocess.run([sys.executable, "-S", str(SCRIPTS / "verify-python-lint.py"),
                           "--skills-dir", str(SKILLS)],
                          capture_output=True, text=True, timeout=60, env=env)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "pyflakes is not installed" in proc.stderr


# ---------------------------------------------------------------------------
# verify-shell-lint
# ---------------------------------------------------------------------------

def test_shell_lint_clean_on_real_repo():
    result = sh_lint.scan(SKILLS, use_shellcheck=False)
    assert result["files_checked"] > 50, result["files_checked"]
    assert result["violations"] == [], result["violations"]


def test_shell_lint_flags_syntax_error(tmp_path):
    skills = make_sh(tmp_path, "#!/usr/bin/env bash\nif [ 1 -eq 1 ]; then\n    echo hi\n")
    result = sh_lint.scan(skills, use_shellcheck=False)
    assert [v["rule"] for v in result["violations"]] == ["bash -n"]
    assert result["violations"][0]["line"] == 4      # bash reports EOF, line 4


def test_shell_lint_accepts_valid_script(tmp_path):
    skills = make_sh(tmp_path, "#!/usr/bin/env bash\nset -euo pipefail\necho ok\n")
    assert sh_lint.scan(skills, use_shellcheck=False)["violations"] == []


def _fake_shellcheck(tmp_path: Path, findings: list[dict]) -> Path:
    """A stand-in `shellcheck` binary that prints the given JSON findings."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "shellcheck"
    payload = json.dumps(findings)
    fake.write_text("#!/bin/sh\ncat <<'JSON'\n" + payload + "\nJSON\n", encoding="utf-8")
    fake.chmod(0o755)
    return bin_dir


def _finding(path: Path, level: str, code: int, line: int = 2) -> dict:
    return {"file": str(path), "line": line, "endLine": line, "column": 1,
            "level": level, "code": code, "message": f"fake {level}"}


def test_shell_lint_shellcheck_error_is_violation(tmp_path, monkeypatch):
    skills = make_sh(tmp_path, "#!/usr/bin/env bash\necho $@\n")
    script = skills / "demo" / "scripts" / "sample.sh"
    bin_dir = _fake_shellcheck(tmp_path, [_finding(script, "error", 2145)])
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    result = sh_lint.scan(skills)
    assert result["shellcheck_ran"] is True
    assert [v["rule"] for v in result["violations"]] == ["SC2145"]


def test_shell_lint_shellcheck_warning_is_only_counted(tmp_path, monkeypatch, capsys):
    skills = make_sh(tmp_path, "#!/usr/bin/env bash\nFOO=1\necho ok\n")
    script = skills / "demo" / "scripts" / "sample.sh"
    bin_dir = _fake_shellcheck(tmp_path, [_finding(script, "warning", 2034)])
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    rc = sh_lint.main(["--skills-dir", str(skills)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "(warn)" in out and "SC2034" in out
    assert "1 warning(s)" in out


def test_shell_lint_skips_shellcheck_when_absent(tmp_path, monkeypatch):
    skills = make_sh(tmp_path, "#!/usr/bin/env bash\necho ok\n")
    monkeypatch.setattr(sh_lint.shutil, "which", lambda name: None)
    result = sh_lint.scan(skills)
    assert result["shellcheck_ran"] is False
    assert result["violations"] == []


# ---------------------------------------------------------------------------
# verify-script-smoke
# ---------------------------------------------------------------------------

MAIN = 'if __name__ == "__main__":\n'


def _make_script(tmp_path: Path, body: str, rel: str = "demo/assets/sample.py") -> Path:
    return make_py(tmp_path, body, rel=rel)


def test_smoke_clean_on_real_repo():
    result = smoke.scan(SKILLS, timeout=15)
    assert result["scripts_with_main"] > 50, result["scripts_with_main"]
    assert result["violations"] == [], result["violations"]
    assert "toolforge-python/assets/cron-template.py" in result["exempt"]


def test_smoke_flags_help_traceback(tmp_path):
    skills = _make_script(tmp_path, MAIN + "    print(undefined_name)\n")
    result = smoke.scan(skills, timeout=15)
    assert len(result["violations"]) == 1
    assert "traceback on --help" in result["violations"][0]["why"]
    assert "NameError" in result["violations"][0]["why"]


def test_smoke_flags_network_call_during_help(tmp_path):
    body = (
        "import socket\n"
        + MAIN +
        "    socket.create_connection(('example.test', 80), timeout=1)\n"
    )
    skills = _make_script(tmp_path, body)
    result = smoke.scan(skills, timeout=15)
    assert len(result["violations"]) == 1
    assert "network call attempted while handling --help" in result["violations"][0]["why"]


def test_smoke_flags_unexpected_exit_code(tmp_path):
    body = "import sys\n" + MAIN + "    sys.exit(3)\n"
    skills = _make_script(tmp_path, body)
    result = smoke.scan(skills, timeout=15)
    assert len(result["violations"]) == 1
    assert "exit 3 on --help" in result["violations"][0]["why"]


def test_smoke_accepts_help_exit_zero_and_argparse_exit_two(tmp_path):
    ok = "import argparse\n" + MAIN + "    argparse.ArgumentParser(description='demo').parse_args()\n"
    two = MAIN + "    raise SystemExit(2)\n"
    skills = _make_script(tmp_path, ok)
    _make_script(tmp_path, two, rel="demo/assets/other.py")
    result = smoke.scan(skills, timeout=15)
    assert result["scripts_with_main"] == 2
    assert result["violations"] == []


def test_smoke_honours_exempt_list(tmp_path):
    """A crashing script in a documented exempt path is skipped, and reported."""
    skills = _make_script(tmp_path, MAIN + "    raise SystemExit(3)\n",
                          rel="toolforge-python/assets/cron-template.py")
    result = smoke.scan(skills, timeout=15)
    assert result["violations"] == []
    assert result["scripts_with_main"] == 0
    assert result["exempt"] == ["toolforge-python/assets/cron-template.py"]


def test_smoke_missing_dependency_is_not_exercised_not_a_violation(tmp_path):
    """A script that cannot import an optional dep never reached its parser, so
    the verdict must not depend on which interpreter ran the check."""
    body = "import definitely_not_installed_module_xyz\n" + MAIN + "    print('hi')\n"
    skills = _make_script(tmp_path, body)
    result = smoke.scan(skills, timeout=15)
    assert result["violations"] == []
    assert result["not_exercised"][0]["missing"] == "definitely_not_installed_module_xyz"


def test_smoke_ignores_python_without_main_block(tmp_path):
    skills = make_py(tmp_path, "def helper():\n    return 1\n")
    result = smoke.scan(skills, timeout=15)
    assert result["scripts_with_main"] == 0
    assert result["violations"] == []
