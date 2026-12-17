#!/usr/bin/env python3
"""verify-response-shapes.py — Check that the response paths the skill scripts
dereference exist in the recorded shape of the API they call.

Bug class: a script reads a field out of an API response along a path the live
response does not have. The canonical case in this repo was
`data.get("query", {}).get("pagetriagelist", [])` — `action=pagetriagelist`
returns `{"pagetriagelist": {"pages": [...]}}` at the *top level*, so the
`.get(…, [])` default silently produced an empty list forever. Tests with mock
payloads shaped like the bug never catch it.

How it works (offline, against scripts/response-shapes.json):

  1. For each `.py` and `.sh` file under the skills tree, find the Action API
     endpoint(s) it calls (`action=…` plus any `list=`/`prop=`/`meta=`), and
     map them to the snapshot key: `pagetriagelist`, `parse`, `wbgetentities`,
     `wbsearchentities`, `wbgetclaims`, or `query+list=…` / `query+meta=…` /
     `query+prop=…` for `action=query`.
  2. Extract the dereference chains in the file — consecutive
     `["key"]` / `.get("key", …)` accesses — and keep those rooted at a
     response-envelope key (`query`, `error`, `pagetriagelist`, `parse`,
     `wbgetentities`, …) so ordinary dictionaries are ignored.
  3. A chain is clean when it resolves in at least one shape recorded for the
     file's endpoint(s). Anything else is a violation, reported with the list
     of keys that *are* available at the failing level.
  4. If none of a file's endpoints is in the snapshot, the file is reported as
     an **unknown endpoint warning**, not a violation (the snapshot covers the
     endpoints the skills read; a new one should be added with
     `scripts/refresh-response-shapes.py --dry-run` then a refresh).

`error`, `continue`, `batchcomplete` and `warnings` are tolerated at the top
level of every response (they appear only in the relevant conditions).

Usage:
    python3 scripts/verify-response-shapes.py
    python3 scripts/verify-response-shapes.py --json
    python3 scripts/verify-response-shapes.py --skills-dir .claude/skills
    python3 scripts/verify-response-shapes.py --max-age-days 0

Exit codes: 0 = clean, 1 = violations found.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"
DEFAULT_SNAPSHOT = SCRIPT_DIR / "response-shapes.json"

CODE_SUFFIXES = {".py", ".sh"}
SKIP_DIR_NAMES = {"__pycache__", ".git", "node_modules"}

# `["key"]` or `.get("key", default)` — the whole call is consumed so that a
# following access can be recognised as part of the same chain.
_KEY = r"""(?:\.get\(\s*["']([^"']+)["']\s*(?:,\s*(?:[^()]|\([^()]*\))*)?\)|\[\s*["']([^"']+)["']\s*\])"""
KEY_ACC = re.compile(_KEY)
VAR_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*$")

# A chain is only treated as a response dereference when it is rooted at a
# variable conventionally holding a decoded response, or starts with one of the
# unambiguous top-level API envelopes (`query`, `pagetriagelist`, `parse`, …).
# This keeps `entity.get("claims", {})` and other ordinary dicts out of scope.
RESPONSE_VARS = {"data", "resp", "response", "res", "payload", "result",
                 "results", "json", "body", "r", "d", "j", "api"}
STRONG_ENVELOPES = {"query", "pagetriagelist", "parse", "wbgetentities",
                    "expandtemplates", "wbsearchentities"}

ACTIONS_RE = re.compile(r"""["']?action["']?\s*[:=]\s*["']?([a-zA-Z]+)""")
LIST_RE = re.compile(r"""(?:["']list["']\s*[:=]\s*["']([a-z|]+)["']|\blist=([a-z|]+))""")
PROP_RE = re.compile(r"""(?:["']prop["']\s*[:=]\s*["']([a-z|]+)["']|\bprop=([a-z|]+))""")
META_RE = re.compile(r"""(?:["']meta["']\s*[:=]\s*["']([a-z|]+)["']|\bmeta=([a-z|]+))""")

# Present on responses only sometimes; never a violation on their own.
OPTIONAL_TOP = {
    "error": {"code": "str", "info": "str", "*": "any"},
    "warnings": {"*": "any"},
    "continue": {"*": "any"},
    "batchcomplete": "bool",
}


def iter_files(skills_dir: Path):
    for path in sorted(skills_dir.rglob("*")):
        if not path.is_file() or path.suffix not in CODE_SUFFIXES:
            continue
        if any(part in SKIP_DIR_NAMES for part in path.parts):
            continue
        yield path


def load_snapshot(path: Path) -> dict:
    return json.loads(path.read_text())


def _findall_values(regex, text) -> set[str]:
    out = set()
    for groups in regex.findall(text):
        if isinstance(groups, str):
            out.add(groups)
        else:
            out.update(g for g in groups if g)
    # `prop=imageinfo|categories` names several modules in one parameter.
    return {part for v in out if v for part in v.split("|") if part}


def endpoints_for(text: str, snapshot: dict):
    """Return (matched snapshot keys, candidate keys, actions seen)."""
    actions = _findall_values(ACTIONS_RE, text)
    lists = _findall_values(LIST_RE, text)
    props = _findall_values(PROP_RE, text)
    metas = _findall_values(META_RE, text)
    candidates = set()
    for action in actions:
        if action == "query":
            candidates.add("query")
            candidates.update(f"query+list={x}" for x in lists)
            candidates.update(f"query+prop={x}" for x in props)
            candidates.update(f"query+meta={x}" for x in metas)
        else:
            candidates.add(action)
    known = {k for k in candidates if k in snapshot.get("endpoints", {})}
    return known, candidates, actions


def envelope_keys(snapshot: dict) -> set[str]:
    keys = set(OPTIONAL_TOP) | set(STRONG_ENVELOPES)
    for entry in snapshot.get("endpoints", {}).values():
        shape = entry.get("shape", {})
        if isinstance(shape, dict):
            keys.update(shape)
    return keys


def extract_chains(text: str):
    """Yield (keys, line, root_var) for every consecutive key-access chain."""
    matches = list(KEY_ACC.finditer(text))
    run: list[re.Match] = []

    def flush():
        if run:
            keys = [g for m in run for g in m.groups() if g]
            if keys:
                line = text.count("\n", 0, run[0].start()) + 1
                before = text[max(0, run[0].start() - 40):run[0].start()]
                m = VAR_RE.search(before)
                yield keys, line, m.group(1) if m else ""
        run.clear()

    for m in matches:
        if run and text[run[-1].end():m.start()].strip() == "":
            run.append(m)
        else:
            yield from flush()
            run.append(m)
    yield from flush()


def _available(node) -> str:
    if isinstance(node, dict):
        keys = sorted(k for k in node if k != "*")
        return ", ".join(keys[:12]) + (" …" if len(keys) > 12 else "")
    if isinstance(node, list):
        return "[list]"
    return f"<{node}>"


def path_check(shape, keys: list[str]) -> tuple[bool, str]:
    node = shape
    for i, key in enumerate(keys):
        if isinstance(node, list):
            if not node:
                return True, ""        # empty array in the sample: no info
            node = node[0]
        if isinstance(node, str):
            if node == "any":
                return True, ""
            # formatversion=1 wraps text values in {"*": "..."}; tolerate it.
            if node == "str" and key == "*":
                return True, ""
            return False, f"{'.'.join(keys[:i + 1])} descends into a {node} value"
        if not isinstance(node, dict):
            return False, f"{'.'.join(keys[:i + 1])} is not an object"
        if key in node:
            node = node[key]
            continue
        if "*" in node:
            node = node["*"]
            continue
        return False, (f"'{key}' is missing under "
                       f"'{'.'.join(keys[:i]) or '<root>'}'; available: {_available(node)}")
    return True, ""


def validate(chain: list[str], shapes: list[tuple[str, dict]], env_keys: set[str]):
    """Return (ok, detail). Tries every recorded shape of the file's endpoints."""
    if chain[0] not in env_keys:
        return True, "not a response path"
    details = []
    for name, shape in shapes:
        ok, detail = path_check(shape, chain)
        if ok:
            return True, ""
        details.append(f"{name}: {detail}")
    return False, "; ".join(details)


def check(skills_dir: Path, snapshot: dict):
    """Return (problems, warnings, counts)."""
    endpoints = snapshot.get("endpoints", {})
    env_keys = envelope_keys(snapshot)
    problems, warnings = [], []
    counts = {"files": 0, "files_with_endpoint": 0, "chains": 0}

    for path in iter_files(skills_dir):
        counts["files"] += 1
        rel = str(path.relative_to(skills_dir.parent))
        text = path.read_text(encoding="utf-8", errors="replace")
        known, candidates, actions = endpoints_for(text, snapshot)
        lists = _findall_values(LIST_RE, text)
        props = _findall_values(PROP_RE, text)
        metas = _findall_values(META_RE, text)
        shapes = [(k, {**endpoints[k]["shape"], **OPTIONAL_TOP}) for k in sorted(known)]

        chains = list(extract_chains(text))
        relevant = [c for c in chains if (c[0][0] in env_keys
                     and (c[2].lower() in RESPONSE_VARS
                          or c[0][0] in STRONG_ENVELOPES))]
        counts["chains"] += len(relevant)

        if not known:
            if relevant:
                warnings.append({
                    "file": rel,
                    "reason": ("unknown endpoint ("
                               + (", ".join(sorted(actions)) or "no action= found")
                               + ") — not in response-shapes.json; add a sample to "
                                 "scripts/refresh-response-shapes.py")})
            continue
        counts["files_with_endpoint"] += 1
        query_covered = any(k == "query" or k.startswith("query+") for k in known)
        submodules = lists | props | metas
        for keys, line, _root in relevant:
            ok, detail = validate(keys, shapes, env_keys)
            if ok:
                continue
            if keys[0] == "query" and "query" in actions:
                path_str = ".".join(keys)
                if not query_covered:
                    warnings.append({
                        "file": f"{rel}:{line}",
                        "reason": (f"reads '{path_str}' but the file's action=query "
                                   f"submodule is not in response-shapes.json")})
                    continue
                if (len(keys) > 1 and keys[1] in submodules
                        and not any(k.startswith("query+") and k.endswith("=" + keys[1])
                                    for k in known)):
                    warnings.append({
                        "file": f"{rel}:{line}",
                        "reason": (f"reads '{path_str}' but query submodule "
                                   f"'{keys[1]}' is not in response-shapes.json")})
                    continue
            problems.append({
                "path": ".".join(keys), "file": f"{rel}:{line}",
                "endpoint": ", ".join(sorted(known)),
                "reason": detail})
    return problems, warnings, counts


def snapshot_age_days(snapshot: dict) -> int | None:
    ts = snapshot.get("generated_at")
    if not ts:
        return None
    try:
        when = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - when).days


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--snapshot", type=Path, default=DEFAULT_SNAPSHOT)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--max-age-days", type=int, default=180,
                    help="warn when the snapshot is older than N days (0 = disable)")
    args = ap.parse_args(argv)

    snapshot = load_snapshot(args.snapshot)
    age = snapshot_age_days(snapshot)
    if args.max_age_days and age is not None and age > args.max_age_days:
        print(f"WARNING: response-shape snapshot is {age} days old — run "
              f"scripts/refresh-response-shapes.py (last: {snapshot.get('generated_at')})",
              file=sys.stderr)

    problems, warnings, counts = check(args.skills_dir, snapshot)

    if args.json:
        print(json.dumps(problems, indent=2))
    else:
        for p in problems:
            print(f"  x {p['path']} ({p['file']}): {p['reason']}")
    for w in warnings:
        print(f"  (warn) {w['file']}: {w['reason']}", file=sys.stderr)

    print(f"\n{counts['files']} code files scanned, {counts['files_with_endpoint']} mapped "
          f"to a recorded endpoint, {counts['chains']} response-path chains checked, "
          f"{len(warnings)} unknown-endpoint warning(s), {len(problems)} violation(s) found.")
    print(f" Shapes recorded live at {snapshot.get('generated_at')} "
          f"({len(snapshot.get('endpoints', {}))} endpoints).")

    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
