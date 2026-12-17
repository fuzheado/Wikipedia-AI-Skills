"""Meta-tests for the verifier suite's own trustworthiness (Tier 3 governance).

A verifier that silently stops matching — a regex that no longer fires, a
snapshot path that moved — would look green forever. This file makes that
failure mode loud:

  1. every scripts/verify-*.py has a registry entry in tests/verifier-mutations.json
     (a missing entry is a FAILURE, never a skip, so a newly added verifier
     without a mutation test is visible in CI);
  2. the verifier exits nonzero on its known-bad fixture with the expected
     message substring;
  3. the verifier exits 0 on the real repository.

Verifiers that genuinely cannot be exercised offline are declared with
`"offline": false` plus a `reason`; they are reported and xfailed, not skipped
silently, and test_offline_false_entries_are_documented pins that contract.

Fixtures live under tests/fixtures/<verifier-stem>/ with the skills-dir layout
each verifier expects. Placeholders in the registry: {fixture} and {repo}.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
REGISTRY_PATH = REPO_ROOT / "tests" / "verifier-mutations.json"
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"


def discover_verifiers() -> list[str]:
    return sorted(p.name for p in SCRIPTS_DIR.glob("verify-*.py"))


def load_registry() -> dict:
    data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict) and isinstance(data.get("verifiers"), dict), \
        "tests/verifier-mutations.json must have a top-level 'verifiers' object"
    return data["verifiers"]


VERIFIERS = discover_verifiers()
REGISTRY = load_registry()


def _resolve(text: str, verifier: str) -> str:
    stem = verifier[:-3] if verifier.endswith(".py") else verifier
    fixture = FIXTURES_DIR / stem
    return text.replace("{fixture}", str(fixture)).replace("{repo}", str(REPO_ROOT))


def _run(verifier: str, extra_args: list[str], extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / verifier), *extra_args],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=180,
    )


def _combined(proc: subprocess.CompletedProcess) -> str:
    return (proc.stdout or "") + (proc.stderr or "")


# ---------------------------------------------------------------------------
# Registry coverage: a missing entry is a FAILURE, not a skip.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("verifier", VERIFIERS)
def test_every_verifier_has_registry_entry(verifier):
    assert verifier in REGISTRY, (
        f"{verifier} has no mutation entry in tests/verifier-mutations.json — "
        f"add a known-bad fixture under tests/fixtures/{verifier[:-3]}/ so the "
        f"verifier is proven to still fire"
    )
    entry = REGISTRY[verifier]
    assert entry.get("expected_message"), f"{verifier}: registry entry needs expected_message"
    expected = entry.get("expected_exit", "nonzero")
    assert expected == "nonzero" or (isinstance(expected, int) and expected != 0), \
        f"{verifier}: expected_exit must be 'nonzero' or a nonzero integer, got {expected!r}"
    if entry.get("fixture"):
        fixture = Path(_resolve(entry["fixture"], verifier))
        assert fixture.is_dir(), f"{verifier}: fixture directory missing: {fixture}"
        assert any(fixture.rglob("*")), f"{verifier}: fixture directory is empty: {fixture}"


def test_registry_has_no_orphan_entries():
    """A registry entry for a deleted verifier would hide the deletion."""
    orphans = sorted(set(REGISTRY) - set(VERIFIERS))
    assert not orphans, f"registry entries without a scripts/verifier: {orphans}"


def test_registry_covers_every_verifier():
    missing = [v for v in VERIFIERS if v not in REGISTRY]
    assert not missing, f"verifiers missing from registry: {missing}"
    assert VERIFIERS, "no scripts/verify-*.py files found"


# ---------------------------------------------------------------------------
# Mutation: known-bad input must fail with the expected message.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("verifier", VERIFIERS)
def test_verifier_fails_on_bad_fixture(verifier):
    if verifier not in REGISTRY:
        pytest.fail(f"{verifier} has no registry entry — cannot run its mutation test")
    entry = REGISTRY[verifier]
    if not entry.get("offline", True):
        pytest.xfail(f"offline: false — {entry.get('reason', 'no reason recorded')}")

    args = [_resolve(a, verifier) for a in entry.get("args", [])]
    env = {k: _resolve(v, verifier) for k, v in (entry.get("env") or {}).items()}
    proc = _run(verifier, args, env)
    output = _combined(proc)

    expected_exit = entry.get("expected_exit", "nonzero")
    if expected_exit == "nonzero":
        assert proc.returncode != 0, (
            f"{verifier} exited 0 on its known-bad fixture — the verifier no longer "
            f"fires (or the fixture stopped triggering it).\nOutput:\n{output}"
        )
    else:
        assert proc.returncode == expected_exit, (
            f"{verifier} exited {proc.returncode}, expected {expected_exit}.\nOutput:\n{output}"
        )
    assert entry["expected_message"] in output, (
        f"{verifier} failed as expected (exit {proc.returncode}) but did not report "
        f"{entry['expected_message']!r} — the failure may be unrelated to the fixture.\n"
        f"Output:\n{output}"
    )


# ---------------------------------------------------------------------------
# No false positives: the real repository must stay clean.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("verifier", VERIFIERS)
def test_verifier_passes_on_real_repo(verifier):
    if verifier not in REGISTRY:
        pytest.fail(f"{verifier} has no registry entry — cannot run its real-repo check")
    entry = REGISTRY[verifier]
    args = [_resolve(a, verifier) for a in entry.get("real_args", [])]
    proc = _run(verifier, args)
    output = _combined(proc)
    hint = ""
    if verifier == "verify-python-lint.py" and "pyflakes is not installed" in output:
        hint = ("\nverify-python-lint.py needs pyflakes in the test interpreter: "
                "run `uv run --with pyflakes python -m pytest tests/ -q`")
    assert proc.returncode == 0, (
        f"{verifier} failed on the real repository (exit {proc.returncode}).\n"
        f"Output:\n{output}{hint}"
    )


# ---------------------------------------------------------------------------
# Honesty of the offline escape hatch.
# ---------------------------------------------------------------------------

def test_offline_false_entries_are_documented():
    """An entry marked offline:false must carry a reason, and is reported."""
    offline_false = {
        name: entry for name, entry in REGISTRY.items()
        if entry.get("offline") is False
    }
    for name, entry in offline_false.items():
        assert entry.get("reason"), (
            f"{name} is marked offline:false without a reason — say why it cannot "
            f"be exercised offline"
        )
    exercised = len(VERIFIERS) - len(offline_false)
    print(f"\nverifier mutation coverage: {exercised}/{len(VERIFIERS)} exercised offline; "
          f"{len(offline_false)} declared offline:false: {sorted(offline_false)}")
