#!/usr/bin/env python3
"""verify-script-smoke.py — Every skill Python script must survive `--help`.

Why this exists: `verify-script-guards.py` runs each script with NO arguments and
checks the zero-argument guard, and `verify-python-syntax.py` proves the file
compiles. Neither runs the argument parser, so two whole classes of defect got
past both:

  * a parser that raises on construction — `argparse.add_argument(envvar=...)`
    in `wikimedia-auth-oauth/assets/oauth2_client.py` is a TypeError before any
    argument is parsed, so `--help` crashed instead of printing help;
  * code that dies between "parser built" and "help printed" — a crash on
    import of a sibling module, a bad default computed at parse time, or a
    script with no parser at all that treats `--help` as its first positional
    argument (`01-diagnose.py` tried to fetch an article called "--help", and
    fired a live API request; `inspect_model.py` opened a file named --help).

What is checked: every `.py` under `--skills-dir` that has an
`if __name__ == "__main__"` block is run as `<interpreter> <script> --help`
with a 15s timeout. A pass is:

  * exit code 0 (help printed) or 2 (argparse error from a parser that wants a
    required positional argument), AND
  * no Python traceback in stdout/stderr, AND
  * no network call was attempted.

The third condition is why the harness injects a `sitecustomize` that patches
`socket.connect`/`create_connection` to log and refuse: `--help` must be a pure
local operation. A script that dials out while printing help is reported as a
violation (never exempted) because the same path runs in CI and in a user's
shell — the exception message names the hosts it tried.

Not-exercised is not a violation: a script that dies on an uncaught
`ModuleNotFoundError` (pywikibot, aiohttp, flask, pandas, ...) or prints its own
"X not installed: pip install X" refusal before parsing arguments never reached
its parser. The verdict would be an artefact of which interpreter ran the check,
so like `verify-script-guards.py` these are counted and reported by missing
module/name, not failed.

Two prose templates (`toolforge-python/assets/*-template.py`) are not runnable
Python at all; they are exempt with a reason, matching verify-python-syntax.py.

Usage:
    python3 scripts/verify-script-smoke.py
    python3 scripts/verify-script-smoke.py --skills-dir .claude/skills
    python3 scripts/verify-script-smoke.py --json
    python3 scripts/verify-script-smoke.py --timeout 15
    python3 scripts/verify-script-smoke.py --files path/to/script.py ...
    python3 scripts/verify-script-smoke.py --list-exempt

Exit codes: 0 = clean, 1 = violations found.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile

PY_ENTRY_RE = re.compile(r"if\s+__name__\s*==\s*['\"]__main__['\"]")
TRACEBACK_MARKER = "Traceback (most recent call last):"
MISSING_MODULE_RE = re.compile(
    r"^(?:ModuleNotFoundError|ImportError): No module named ['\"]([A-Za-z0-9_.]+)['\"]",
    re.M,
)
# A script may refuse to start because an optional dependency is absent: the
# message is its own, not a traceback. Same meaning as the traceback case.
DEP_MESSAGE_RE = re.compile(
    r"(?i)(?:not installed|missing dependency|pip install|No module named)"
)
# Names the missing package in those self-written refusal messages.
DEP_NAME_RES = (
    re.compile(r"Missing dependency:\s*(?!pip\b)([A-Za-z0-9_.-]+)"),
    re.compile(r"([A-Za-z0-9_.-]+) not installed", re.I),
    re.compile(r"pip install\s+([A-Za-z0-9_.-]+)"),
)

# Relative to the skills directory. Each entry needs a reason.
EXEMPT: dict[str, str] = {
    "toolforge-python/assets/cron-template.py":
        "prose template: instructions plus a fenced code block, copied by the reader",
    "toolforge-python/assets/flask-app-template.py":
        "prose template: instructions plus a fenced code block, copied by the reader",
}

# Same caller-specific variables verify-script-guards.py scrubs, so the verdict
# cannot differ between CI and a configured developer machine.
ENV_SCRUB_RE = re.compile(r"^(?:TOOLFORGE_|WIKIMEDIA_|WMCLOUD_|WMF_|SSH_)", re.I)

NETLOG_ENV = "VERIFY_SMOKE_NETLOG"

BLOCKER_SITECUSTOMIZE = '''
import os
import socket

_log = os.environ.get("__NETLOG_ENV__")

def _record(entry):
    if _log:
        with open(_log, "a", encoding="utf-8") as fh:
            fh.write(entry + "\\n")

def _blocked_connect(self, address, *a, **k):
    _record("socket.connect %s" % (address,))
    raise OSError("NETWORK BLOCKED (verify-script-smoke harness)")

def _blocked_create(address, *a, **k):
    _record("socket.create_connection %s" % (address,))
    raise OSError("NETWORK BLOCKED (verify-script-smoke harness)")

socket.socket.connect = _blocked_connect
socket.create_connection = _blocked_create
'''.replace("__NETLOG_ENV__", NETLOG_ENV)


def gitignored_paths(paths: list[pathlib.Path]) -> set[pathlib.Path]:
    """Subset of `paths` that git ignores; empty when git cannot be consulted.

    Duplicated from verify-script-guards.py — the verifiers are standalone by
    design. Keeps a local ignored scratch tree from adding scripts CI never sees.
    """
    if not paths:
        return set()
    try:
        root = pathlib.Path(os.path.commonpath([str(p.parent) for p in paths]))
        proc = subprocess.run(
            ["git", "check-ignore", "-z", "--stdin"],
            cwd=root,
            input="\0".join(str(p) for p in paths) + "\0",
            capture_output=True, text=True)
    except (OSError, ValueError):
        return set()
    if proc.returncode not in (0, 1):
        return set()
    return {pathlib.Path(p).resolve() for p in proc.stdout.split("\0") if p}


def build_sandbox(skills_dir: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """Copy the skills tree and write the network-blocking harness."""
    work = pathlib.Path(tempfile.mkdtemp(prefix="verify-script-smoke-"))
    ignored = gitignored_paths([p for p in skills_dir.rglob("*")])

    def _skip(src_dir: str, names: list[str]) -> set[str]:
        return {n for n in names if (pathlib.Path(src_dir) / n).resolve() in ignored}

    shutil.copytree(skills_dir, work / "skills", ignore=_skip)
    harness = work / "harness"
    harness.mkdir()
    (harness / "sitecustomize.py").write_text(BLOCKER_SITECUSTOMIZE, encoding="utf-8")
    return work, harness


def smoke_env(harness: pathlib.Path, netlog: pathlib.Path) -> dict:
    env = dict(os.environ)
    for var in [k for k in env if ENV_SCRUB_RE.match(k)]:
        env.pop(var, None)
    env["PYTHONPATH"] = str(harness)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env[NETLOG_ENV] = str(netlog)
    for var in ("http_proxy", "https_proxy", "all_proxy",
                "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env[var] = "http://127.0.0.1:9"
    for var in ("NO_PROXY", "no_proxy"):
        env.pop(var, None)
    return env


def run_help(cmd: list[str], cwd: pathlib.Path, env: dict,
             timeout: float) -> tuple[int | str, str]:
    """Run `cmd --help`; return (rc or 'TIMEOUT', combined output)."""
    p = subprocess.Popen(cmd + ["--help"], cwd=str(cwd), env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, start_new_session=True)
    try:
        out = p.communicate(timeout=timeout)[0]
        return p.returncode, out.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            p.kill()
        p.communicate()
        return "TIMEOUT", ""


def last_line(text: str) -> str:
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    return lines[-1][:160] if lines else "(no output)"


def classify(rc, out: str, netlog: str, timeout: float) -> tuple[str, str]:
    """Return (verdict, detail): verdict in {'ok', 'violation', 'not_exercised'}."""
    if netlog.strip():
        hosts = sorted({ln.split(" ", 1)[-1] for ln in netlog.strip().splitlines()})
        return "violation", f"network call attempted while handling --help: {', '.join(hosts[:3])}"
    if rc == "TIMEOUT":
        return "violation", f"did not exit within {timeout:g}s on --help"
    if TRACEBACK_MARKER in out:
        m = MISSING_MODULE_RE.search(out)
        if m:
            return "not_exercised", m.group(1)
        return "violation", f"traceback on --help: {last_line(out)}"
    if rc in (0, 2):
        return "ok", ""
    if DEP_MESSAGE_RE.search(out):
        for pattern in DEP_NAME_RES:
            m = pattern.search(out)
            if m:
                return "not_exercised", m.group(1)
        return "not_exercised", last_line(out)
    return "violation", f"exit {rc} on --help: {last_line(out)}"


def scan(skills_dir: pathlib.Path, timeout: float,
         only_files: list[pathlib.Path] | None = None) -> dict:
    """Smoke-run every candidate script; return the result dict."""
    work, harness = build_sandbox(skills_dir)
    try:
        root = work / "skills"
        netlog = work / "netlog.txt"
        env = smoke_env(harness, netlog)
        if only_files:
            targets = []
            for f in only_files:
                try:
                    targets.append(root / f.resolve().relative_to(skills_dir.resolve()))
                except ValueError:
                    continue
        else:
            targets = sorted(root.rglob("*.py"))

        violations: list[dict] = []
        not_exercised: list[dict] = []
        exempted: list[str] = []
        candidates = 0
        for path in targets:
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            if not PY_ENTRY_RE.search(path.read_text(encoding="utf-8", errors="replace")):
                continue
            if rel in EXEMPT:
                exempted.append(rel)
                continue
            candidates += 1
            if netlog.exists():
                netlog.unlink()
            rc, out = run_help([sys.executable, str(path)], work, env, timeout)
            netlog_text = netlog.read_text(encoding="utf-8") if netlog.exists() else ""
            verdict, detail = classify(rc, out, netlog_text, timeout)
            if verdict == "violation":
                violations.append({"file": rel, "rule": "--help smoke", "why": detail})
            elif verdict == "not_exercised":
                not_exercised.append({"file": rel, "missing": detail, "exit_code": rc})
        return {
            "skills_dir": str(skills_dir),
            "scripts_with_main": candidates,
            "violations": violations,
            "not_exercised": not_exercised,
            "exempt": exempted,
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Run `--help` on every skill .py with a __main__ block; it must "
                    "exit 0 or 2 without a traceback or a network call.")
    ap.add_argument("--skills-dir", default=".claude/skills")
    ap.add_argument("--timeout", type=float, default=15.0,
                    help="seconds a single --help run may take (default 15)")
    ap.add_argument("--files", nargs="*", type=pathlib.Path,
                    help="only smoke-run these script paths")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--list-exempt", action="store_true")
    args = ap.parse_args(argv)

    if args.list_exempt:
        for rel, why in EXEMPT.items():
            print(f"{rel}\n    {why}")
        return 0

    skills_dir = pathlib.Path(args.skills_dir)
    if not skills_dir.is_dir():
        print(f"skills dir not found: {skills_dir}", file=sys.stderr)
        return 2

    result = scan(skills_dir, args.timeout, only_files=args.files or None)

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        for v in result["violations"]:
            print(f"{v['file']}: {v['why']}")
        for u in result["not_exercised"]:
            print(f"(not exercised) {u['file']}: {u['missing']}")
        tail = ""
        if result["not_exercised"]:
            missing = sorted({u["missing"] for u in result["not_exercised"]})
            tail = (f"; {len(result['not_exercised'])} not exercised (missing: "
                    f"{', '.join(missing)})")
        print(f"{result['scripts_with_main']} script(s) smoke-run with --help, "
              f"{len(result['violations'])} violation(s), "
              f"{len(result['exempt'])} exempt (prose templates, see --list-exempt)"
              f"{tail}")
    return 1 if result["violations"] else 0


if __name__ == "__main__":
    sys.exit(main())
