#!/usr/bin/env python3
"""verify-python-lint.py — Pyflakes-class defects in the skills' Python assets.

Why this exists: a Python file can compile cleanly and still be broken at
runtime. `verify-python-syntax.py` proves every skill `.py` parses, and that is
where the suite stopped. It cannot see a name that is used but never defined
(F821) or a dict literal that defines the same key twice so the second silently
wins (F601). Both classes shipped in the tree:

  * `wikimedia-auth-oauth/assets/oauth2_client.py` — `sys.exit(1)` with no
    `import sys`, so the CLI's "missing credentials" branch crashed with
    NameError exactly when it was supposed to print a helpful refusal.
  * `wikidata/assets/wikidata-entity-fetcher.py` — the qualifier loop filled
    `q_parts` and then appended to `qparts`, so every verbose fetch died on the
    first qualifier.
  * `wikipedia-templates/assets/template-inspector.py` — `format_plain` read a
    local named `templates` that does not exist (the variable is
    `templates_list`), so every plain-text report raised NameError.
  * `wikipedia-citations/assets/citoid_fetcher.py` — `TYPE_MAP` declared
    "patent" and "statute" twice; the duplicate "statute": "cite web" silently
    overrode "cite legislation".

Only those two serious classes are reported (pyflakes reports a repeated key
once per occurrence, so one duplicated key yields two F601 findings). Style findings pyflakes also
emits (F401 unused import, F541 f-string without placeholders, E501 and
friends) are deliberately out of scope: the tree has hundreds of them and a
verifier that fails on noise gets disabled. Syntax errors are NOT duplicated
here — `verify-python-syntax.py` owns them — so a file that does not compile is
skipped by this check.

A deliberate duplicate key (a lookup table showing two variants, a negative
example in a docstring) is legal if the offending line, or the line above it,
carries an allow marker:

    "statute": "cite web",   # lint-allow: F601

`lint-allow` alone excuses every reported class on that line and the next; a
colon followed by codes (`# lint-allow: F601, F821`) excuses only those codes.
Marked findings are counted and printed (`--json` includes them), never hidden.

Dependency — CI must install pyflakes
-------------------------------------
This verifier shells out to nothing: it imports the `pyflakes` module and
filters its messages by class. Add `pyflakes` to the CI job and to
requirements.txt, e.g.:

    pip install pyflakes
    # or, without touching the interpreter:
    uv run --with pyflakes python scripts/verify-python-lint.py

Without the module it prints an install hint and exits 2 — never 0, so a
missing dependency cannot masquerade as a clean tree.

Usage:
    python3 scripts/verify-python-lint.py
    python3 scripts/verify-python-lint.py --skills-dir .claude/skills
    python3 scripts/verify-python-lint.py --json
    python3 scripts/verify-python-lint.py --list-exempt

Exit codes: 0 = clean, 1 = violations found, 2 = pyflakes not installed.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

# Relative to the skills directory. Each entry needs a reason.
EXEMPT: dict[str, str] = {
    "toolforge-python/assets/cron-template.py":
        "prose template: instructions plus a fenced code block, copied by the reader",
    "toolforge-python/assets/flask-app-template.py":
        "prose template: instructions plus a fenced code block, copied by the reader",
}

# The serious classes, keyed by pyflakes message class name, valued by the
# code the rest of the Python ecosystem (ruff, flake8) uses for it.
RULE_BY_CLASS: dict[str, str] = {
    "UndefinedName": "F821",
    "MultiValueRepeatedKeyLiteral": "F601",
    "MultiValueRepeatedKeyVariable": "F601",
}

ALLOW = "lint-allow"
CODE_RE = re.compile(r"\bF\d{3}\b")

INSTALL_HINT = (
    "pyflakes is not installed, so verify-python-lint.py cannot run.\n"
    "Install it and re-run:\n"
    "  pip install pyflakes\n"
    "  uv run --with pyflakes python scripts/verify-python-lint.py\n"
)


def load_pyflakes():
    """Import the pyflakes modules this verifier needs, or return None."""
    try:
        from pyflakes import api, messages
    except ImportError:
        return None
    return api, messages


class Collector:
    """pyflakes reporter that keeps the messages we care about, by class."""

    def __init__(self, messages_mod):
        classes = {}
        for name, code in RULE_BY_CLASS.items():
            cls = getattr(messages_mod, name, None)
            if cls is not None:
                classes[cls] = code
        self._classes = classes
        self.found: list[dict] = []
        self.syntax_errors = 0

    # pyflakes' reporter protocol ------------------------------------------------
    def flake(self, message) -> None:
        code = self._classes.get(type(message))
        if code is None:
            return
        try:
            text = message.message % message.message_args
        except (TypeError, ValueError):            # pragma: no cover
            text = str(message)
        self.found.append({
            "line": message.lineno or 0,
            "col": (message.col or 0) + 1,
            "code": code,
            "message": text,
        })

    def syntaxError(self, filename, msg, lineno, offset, text) -> None:
        # Covered by verify-python-syntax.py; counted here only to say so.
        self.syntax_errors += 1

    def unexpectedError(self, filename, msg) -> None:
        self.syntax_errors += 1


def allowed_lines(lines: list[str]) -> dict[int, set[str]]:
    """Map line number -> codes excused there ('*' = every reported class).

    A marker excuses its own line and the one below it, so both the trailing
    comment form and the comment-above form work::

        # lint-allow: F601  (duplicate key kept deliberately)
        "statute": "cite web",

        "statute": "cite web",  # lint-allow
    """
    allowed: dict[int, set[str]] = {}
    for i, text in enumerate(lines, start=1):
        if ALLOW not in text:
            continue
        rest = text.split(ALLOW, 1)[1].lstrip()
        codes = set(CODE_RE.findall(rest)) if rest.startswith(":") else set()
        for target in (i, i + 1):
            allowed.setdefault(target, set()).update(codes or {"*"})
    return allowed


def check(skills_dir: pathlib.Path, pyflakes_modules) -> dict:
    """Lint every skill .py; return a result dict (see main's --json shape)."""
    api, messages = pyflakes_modules
    violations: list[dict] = []
    allowed: list[dict] = []
    exempted: list[str] = []
    checked = 0
    syntax_broken = 0

    for path in sorted(skills_dir.rglob("*.py")):
        rel = str(path.relative_to(skills_dir))
        if rel in EXEMPT:
            exempted.append(rel)
            continue
        checked += 1
        text = path.read_text(encoding="utf-8", errors="replace")
        collector = Collector(messages)
        api.check(text, str(path), collector)
        if collector.syntax_errors:
            # verify-python-syntax.py reports it; nothing to do here.
            syntax_broken += 1
            continue
        markers = allowed_lines(text.splitlines())
        for finding in collector.found:
            excuse = markers.get(finding["line"], set())
            entry = {"file": rel, **finding}
            if "*" in excuse or finding["code"] in excuse:
                allowed.append(entry)
            else:
                violations.append(entry)

    counts: dict[str, int] = {}
    for v in violations:
        counts[v["code"]] = counts.get(v["code"], 0) + 1
    return {
        "skills_dir": str(skills_dir),
        "files_checked": checked,
        "counts_by_rule": counts,
        "violations": violations,
        "allow_marked": allowed,
        "exempt": exempted,
        "syntax_broken_skipped": syntax_broken,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Pyflakes-class defects (F821 undefined name, F601 duplicate "
                    "dict key) in the skills' .py files.")
    ap.add_argument("--skills-dir", default=".claude/skills")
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

    modules = load_pyflakes()
    if modules is None:
        print(INSTALL_HINT, file=sys.stderr)
        return 2

    result = check(skills_dir, modules)

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        for v in result["violations"]:
            print(f"{v['file']}:{v['line']}:{v['col']}: {v['code']} {v['message']}")
        for a in result["allow_marked"]:
            print(f"(allow-marked) {a['file']}:{a['line']}: {a['code']} {a['message']}")
        counts = result["counts_by_rule"]
        by_rule = ", ".join(f"{code}={counts.get(code, 0)}" for code in sorted({"F821", "F601"}))
        extra = (f", {result['syntax_broken_skipped']} syntax-broken file(s) skipped "
                 f"(see verify-python-syntax.py)"
                 if result["syntax_broken_skipped"] else "")
        print(f"{result['files_checked']} python file(s) linted, "
              f"{len(result['violations'])} violation(s) ({by_rule}), "
              f"{len(result['allow_marked'])} allow-marked, "
              f"{len(result['exempt'])} exempt (prose templates, see --list-exempt)"
              f"{extra}")
    return 1 if result["violations"] else 0


if __name__ == "__main__":
    sys.exit(main())
