#!/usr/bin/env python3
"""verify-shell-lint.py — Shell scripts under `.claude/skills` must parse, and must
pass shellcheck's error severity when shellcheck is installed.

Why this exists: the skills ship shell entry points (`scripts/*.sh`, `assets/*.sh`)
and nothing in the suite ever read one. A `.sh` with an unbalanced `if` still looks
fine in review and runs far enough to fail opaquely at the user's terminal; two real
defects were live while every verifier reported clean:

  * `wikipedia-reference-verifiability/scripts/check-status.sh:25` — SC2145, an
    `echo "Checking status for: $@"` that mixes a string with an array, so the
    status line printed only the first title (`$*` is the fix).
  * `wikimedia-i18n-l10n-for-tools/scripts/language-fallback.sh:117` — SC1130, a
    `fi:en` row in the heredoc-style fallback table parsed as the `fi` reserved
    word followed by `:`, which shellcheck flags as missing a space. The data
    table was also being parsed as unreachable commands; it is now a quoted
    heredoc, which is what the lookup already wanted.

Two checks, two severities:

  1. `bash -n <file>` (subprocess, no dependency). A non-zero exit is a
     VIOLATION: the file cannot be parsed, full stop.
  2. `shellcheck` — only when the binary is on PATH. Its `error` level is a
     VIOLATION; its `warning` level is reported and counted but does NOT fail the
     run (the tree carries ~60 legitimate warnings such as SC2034 on exported
     variables, and a verifier that fails on style gets switched off). `info`,
     `style` and `note` findings are counted in the JSON output only. When
     shellcheck is missing the run says so in the summary and still enforces
     check 1 — install `shellcheck` (or `uv run --with shellcheck-py ...`) in CI
     to get check 2.

Usage:
    python3 scripts/verify-shell-lint.py
    python3 scripts/verify-shell-lint.py --skills-dir .claude/skills
    python3 scripts/verify-shell-lint.py --json
    python3 scripts/verify-shell-lint.py --no-shellcheck

Exit codes: 0 = clean, 1 = violations found.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import shutil
import subprocess
import sys

SHELLCHECK_LEVELS = ("error", "warning", "info", "style")


def bash_syntax(path: pathlib.Path) -> dict | None:
    """Run `bash -n path`. Return a violation dict, or None when it parses."""
    try:
        proc = subprocess.run(["bash", "-n", str(path)],
                              capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:      # pragma: no cover
        return {"file": str(path), "line": 0, "rule": "bash -n",
                "why": f"could not run bash -n: {exc}", "text": ""}
    if proc.returncode == 0:
        return None
    first = (proc.stderr.strip().splitlines() or ["bash -n failed"])[0]
    line = 0
    # bash prints "file: line N: message"
    parts = first.split("line ")
    if len(parts) > 1:
        digits = parts[1].split(":", 1)[0].strip()
        if digits.isdigit():
            line = int(digits)
    return {"file": str(path), "line": line, "rule": "bash -n",
            "why": first.replace(f"{path}: ", ""), "text": ""}


def shellcheck_findings(paths: list[pathlib.Path],
                        skills_dir: pathlib.Path) -> tuple[list[dict], list[dict], int, bool]:
    """Run shellcheck once over all files.

    Return (errors, warnings, other_count, ran). `ran` is False when the binary is
    absent or its output could not be parsed.
    """
    binary = shutil.which("shellcheck")
    if binary is None:
        return [], [], 0, False
    if not paths:
        return [], [], 0, True
    try:
        proc = subprocess.run([binary, "--format=json", "-S", "style", *[str(p) for p in paths]],
                              capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired):              # pragma: no cover
        return [], [], 0, False
    try:
        items = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError:
        print("warning: could not parse shellcheck JSON output; shellcheck checks "
              "skipped for this run", file=sys.stderr)
        return [], [], 0, False
    errors: list[dict] = []
    warnings: list[dict] = []
    other = 0
    for item in items:
        fname = pathlib.Path(item.get("file", ""))
        try:
            rel = str(fname.resolve().relative_to(skills_dir.resolve()))
        except ValueError:
            rel = str(fname)
        entry = {
            "file": rel,
            "line": item.get("line", 0),
            "rule": f"SC{item.get('code', 0)}",
            "why": (item.get("message") or "").strip(),
            "level": item.get("level", ""),
        }
        level = item.get("level", "")
        if level == "error":
            errors.append(entry)
        elif level == "warning":
            warnings.append(entry)
        else:
            other += 1
    return errors, warnings, other, True


def scan(skills_dir: pathlib.Path, use_shellcheck: bool = True) -> dict:
    """Lint every .sh under skills_dir; return the result dict."""
    files = sorted(skills_dir.rglob("*.sh"))
    violations: list[dict] = []
    checked = 0
    for path in files:
        checked += 1
        bad = bash_syntax(path)
        if bad:
            try:
                bad["file"] = str(path.relative_to(skills_dir))
            except ValueError:
                pass
            violations.append(bad)

    warnings: list[dict] = []
    other = 0
    shellcheck_ran = False
    if use_shellcheck:
        errors, warnings, other, shellcheck_ran = shellcheck_findings(files, skills_dir)
        violations.extend(errors)

    counts: dict[str, int] = {}
    for v in violations:
        counts[v["rule"]] = counts.get(v["rule"], 0) + 1
    return {
        "skills_dir": str(skills_dir),
        "files_checked": checked,
        "violations": violations,
        "warnings": warnings,
        "other_findings": other,
        "shellcheck_ran": shellcheck_ran,
        "counts_by_rule": counts,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="bash -n (and shellcheck errors, when available) for skill .sh files.")
    ap.add_argument("--skills-dir", default=".claude/skills")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-shellcheck", action="store_true",
                    help="skip the shellcheck pass even if the binary is installed")
    args = ap.parse_args(argv)

    skills_dir = pathlib.Path(args.skills_dir)
    if not skills_dir.is_dir():
        print(f"skills dir not found: {skills_dir}", file=sys.stderr)
        return 2

    result = scan(skills_dir, use_shellcheck=not args.no_shellcheck)

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        for v in result["violations"]:
            print(f"{v['file']}:{v['line']}: {v['rule']} — {v['why']}")
        for w in result["warnings"]:
            print(f"(warn) {w['file']}:{w['line']}: {w['rule']} — {w['why']}")
        sc = ("shellcheck: %d warning(s), %d info/style/note finding(s)"
              % (len(result["warnings"]), result["other_findings"])
              if result["shellcheck_ran"]
              else "shellcheck not run (binary missing or --no-shellcheck)")
        print(f"{result['files_checked']} shell file(s) checked, "
              f"{len(result['violations'])} violation(s); {sc}")
    return 1 if result["violations"] else 0


if __name__ == "__main__":
    sys.exit(main())
