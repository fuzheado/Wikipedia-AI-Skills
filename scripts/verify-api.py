#!/usr/bin/env python3
"""verify-api.py — Check every Wikimedia Action API invocation in the skills
against the ground-truth module surface (scripts/api-surface.json).

Catches hallucinated API calls at three levels:

  * MODULES    action=querry, prop=revisons, meta=siteifno,
               action=templatestyles, list=allpagges
  * PARAMETERS names, checked against the module the call actually invokes
               (not one global union), so `action=parse&iiurlwidth=800`
               (an imageinfo-only parameter) is flagged
  * VALUES     enumerated parameter values — `rvprop=totallyfake`,
               `format=jsonn`, `siprop=bogus`, `generator=totallyfake`.
               Values are URL-unquoted, split on `|` and checked for
               membership, so `prop=revisions%7Cbogus` no longer slips past
               the token filter.

Calls are found in .md, .py and .sh files under the skills directory, in
three shapes:
  * api.php URLs (query string parameters)
  * python/JSON dict literals — {"action": "query", "prop": "revisions", ...}
  * curl request bodies — --data-urlencode "action=query", -d "action=edit"

The registry is generated from live paraminfo on enwiki/wikidata/commons/
wikisource (scripts/refresh-api-surface.py).

Intentional leniency (all deliberate, none of it hides a wrong value):
  * templated/placeholder tokens (shell or python variables, `{{...}}`,
    `<...>`, `$(...)`) are skipped, never guessed at
  * when the call's module set cannot be resolved (unknown action, an
    unknown or templated prop/list/meta/generator token, or a module with no
    registry entry) the parameter-name check falls back to the global union
    of all known parameter names — the unresolved token itself is already
    reported, so no second false-positive error is piled on top; a query
    call that names no prop/list/meta/generator submodule also falls back,
    since it never says which module's parameters it means
  * generator-prefixed variants (`gsrsearch`, `grvprop`) are accepted for any
    module that has the unprefixed parameter
  * `formatversion` is a main-module parameter that paraminfo omits, so it is
    always accepted
  * only enumerated parameters (paraminfo `type` reported as a list) are
    value-checked; free-form strings, integers, timestamps and booleans are
    not, and boolean-style enums (`["no", "yes"]`, e.g. `redirects`) are
    skipped because MediaWiki also accepts 1/0/true/false/empty for them
  * calls on a line that labels itself an anti-pattern or a bad example
    ("❌", "BAD", "anti-pattern", "invalid", "unrecognized", "deprecated",
    "never", "don't", "wrong") are skipped — the doc is warning about the
    call, not recommending it
  * `action=raw` in a dict/curl body is an index.php action (raw wikitext),
    not an api.php module, so it is skipped there; in an api.php URL it is
    still a violation
  * dict literals only count as API calls when they have an `action` key or a
    `prop`/`list`/`meta` value that looks like a module token, and only their
    top-level pairs are read (nested `json.dumps({...})` payloads are data,
    not parameters)
  * paraminfo module keys are namespaced `main`, `query`, `query+<submodule>`
    and `action:<name>`; a call whose action is not in `module_params` falls
    back to the global maps exactly as above

Usage:
    python3 scripts/verify-api.py
    python3 scripts/verify-api.py --skills-dir .claude/skills
    python3 scripts/verify-api.py --json

Exit codes: 0 = clean, 1 = violations found.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SURFACE = SCRIPT_DIR / "api-surface.json"
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"

# api.php URLs in markdown prose, python strings and shell scripts.
API_URL_RE = re.compile(
    "https?://[^\\s\\)\\]>'\"`]*api\\.php[^\\s\\)\\]>'\"`]*"
)
TOKEN_RE = re.compile(r"[a-z][a-z0-9_-]*")
KEY_RE = re.compile(r"[a-z0-9_]+")
# Values that are safe to membership-check: enum tokens only. Anything with a
# `$`, `{`, `<`, `%`, `*`, whitespace, ... is a placeholder or a free-form value.
SAFE_VALUE_RE = re.compile(r"[A-Za-z0-9_.!+/:-]+")

SKILL_SUFFIXES = (".md", ".py", ".sh")
DICT_SUFFIXES = (".md", ".py")
CURL_SUFFIXES = (".md", ".sh")

DICT_HINT_RE = re.compile(r"""["'](?:action|prop|list|meta)["']\s*:""")
MAX_DICT_SPAN = 4000

CURL_RE = re.compile(r"\bcurl\b")
DATA_FLAG = r"(?:--data(?:-raw|-binary|-urlencode)?|-d)"
DATA_QUOTED_RE = re.compile(
    DATA_FLAG + r"""\s+(['"])([A-Za-z_][A-Za-z0-9_]*)=((?:(?!\1).)*)\1"""
)
DATA_UNQUOTED_RE = re.compile(
    DATA_FLAG + r"""\s+([A-Za-z_][A-Za-z0-9_]*)=(\S+)"""
)

# prop/list/meta under action=query are checked as module tokens, not as
# enumerated values, so their (much better) token messages are not duplicated.
TOKEN_KEY_KINDS = ("prop", "list", "meta")

# index.php-only actions that are not api.php modules; skipped for dict/curl
# bodies because those do not say which entry point they call.
NON_API_ACTIONS = {"raw"}

# A call on a line that says it is a bad example is a warning, not a suggestion.
CUE_RE = re.compile(
    r"❌|\bbad\b|\banti-?pattern\b|\binvalid\b|\bunrecognized\b"
    r"|\bdeprecated\b|\bnever\b|\bdon'?t\b|\bwrong\b",
    re.I,
)

# Boolean parameters: public docs use `redirects=1`, and MediaWiki accepts
# 1/0/true/false/empty for a boolean regardless of the ["no", "yes"] enum
# paraminfo reports.
BOOLEAN_VALUES = {"no", "yes"}


# ---------------------------------------------------------------------------
# Call extraction
# ---------------------------------------------------------------------------

def parse_query_string(qs: str) -> dict:
    """Parse a URL query string into {key: raw_value} (values stay encoded)."""
    qs = qs.replace("&amp;", "&")
    params = {}
    for kv in qs.split("&"):
        if "=" not in kv:
            continue
        k, v = kv.split("=", 1)
        k = unquote(k)
        if k:
            params[k] = v
    return params


def token_values(raw: str | None) -> list[str]:
    """Split a pipe-separated parameter value (URL-unquoted) into tokens."""
    return [t.strip() for t in unquote(raw or "").split("|") if t.strip()]


def _normalize(action, params: dict, snippet: str, kind: str,
               offset: int = 0) -> dict:
    """Normalize one call: action name + {key: raw_value|None} + snippet."""
    act = None
    if action is not None:
        act = unquote(str(action)).strip()
        if not re.fullmatch(r"[a-z][a-z0-9_-]*", act):
            act = None
    clean = {k: (None if v is None else str(v))
             for k, v in params.items() if k != "action"}
    return {"action": act, "params": clean, "snippet": snippet,
            "kind": kind, "offset": offset}


def parse_api_call(url: str) -> dict:
    """Extract action/prop/list/meta from an api.php URL query string.

    Kept for callers that want the old summary shape; scan_file() uses the
    richer _normalize() record instead.
    """
    qs = url.split("?", 1)[1] if "?" in url else ""
    params = parse_query_string(qs) if qs else {}
    call = _normalize(params.get("action", "query") or "query", params, url, "url")
    out = {"action": call["action"] or "query", "keys": sorted(params)}
    for kind in TOKEN_KEY_KINDS:
        if kind in params:
            out[kind] = [t for t in token_values(params[kind])
                         if TOKEN_RE.fullmatch(t)]
    return out


def _matching_brace(text: str, start: int, limit: int) -> int | None:
    """Index just past the brace matching text[start] (or None if unbalanced)."""
    depth = 0
    quote = None
    i = start
    end_limit = min(len(text), start + limit)
    while i < end_limit:
        c = text[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return None


def _top_level_pairs(body: str) -> dict[str, str]:
    """String-valued pairs at brace depth 1 of a dict literal body.

    Nested objects/arrays/calls are skipped (depth > 0), so a nested payload
    such as `json.dumps({"id": "Q42"})` does not leak its keys into the call.
    """
    inner = body[1:-1] if body.startswith("{") and body.endswith("}") else body
    segments = []
    buf = []
    depth = 0
    quote = None
    i = 0
    while i < len(inner):
        c = inner[i]
        if quote:
            buf.append(c)
            if c == "\\" and i + 1 < len(inner):
                buf.append(inner[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
            buf.append(c)
        elif c in "{[(":
            depth += 1
            buf.append(c)
        elif c in "}])":
            depth -= 1
            buf.append(c)
        elif c == "#":
            # python comment: skip to end of line so commas/quotes inside it
            # neither split the segment nor hide the next key
            nl = inner.find("\n", i)
            i = len(inner) if nl == -1 else nl
            buf.append(" ")
            continue
        elif c == "," and depth == 0:
            segments.append("".join(buf))
            buf = []
        else:
            buf.append(c)
        i += 1
    segments.append("".join(buf))
    pairs: dict[str, str] = {}
    for seg in segments:
        m = re.fullmatch(
            r"""["']?([A-Za-z_][A-Za-z0-9_]*)["']?\s*:\s*(?:"([^"]*)"|'([^']*)')""",
            seg.strip(), flags=re.S)
        if m:
            key = m.group(1)
            val = m.group(2) if m.group(2) is not None else m.group(3)
            pairs.setdefault(key, val)
    return pairs


def _looks_like_call(pairs: dict[str, str]) -> bool:
    """True when a dict/curl body is plausibly an Action API call."""
    if "action" in pairs:
        return True
    for kind in TOKEN_KEY_KINDS:
        raw = pairs.get(kind)
        if raw and all(TOKEN_RE.fullmatch(t) for t in token_values(raw)):
            return True
    return False


def _dict_calls(text: str):
    """Yield api calls written as python/JSON dict literals."""
    for m in re.finditer(r"\{", text):
        start = m.start()
        end = _matching_brace(text, start, MAX_DICT_SPAN)
        if end is None:
            continue
        body = text[start:end]
        if not DICT_HINT_RE.search(body[:300]):
            continue
        pairs = _top_level_pairs(body)
        if not _looks_like_call(pairs):
            continue
        action = pairs.get("action", "query")
        yield _normalize(action, pairs, " ".join(body.split()), "dict", start)


def _curl_calls(text: str):
    """Yield api calls written as curl request bodies."""
    marks = [m.start() for m in CURL_RE.finditer(text)]
    for i, start in enumerate(marks):
        end = marks[i + 1] if i + 1 < len(marks) else len(text)
        seg = text[start:end]
        pairs: dict[str, str] = {}
        for m in DATA_QUOTED_RE.finditer(seg):
            pairs.setdefault(m.group(2), m.group(3))
        for m in DATA_UNQUOTED_RE.finditer(seg):
            pairs.setdefault(m.group(1), m.group(2))
        if not pairs:
            continue                      # plain URL call, handled as a URL
        # A curl invocation may carry its query string in the URL as well as
        # in --data-urlencode flags; merge them into one logical call.
        um = API_URL_RE.search(seg)
        if um and "?" in um.group(0):
            for k, v in parse_query_string(um.group(0).split("?", 1)[1]).items():
                if k != "action":
                    pairs.setdefault(k, v)
        if not _looks_like_call(pairs):
            continue
        action = pairs.get("action") or "query"
        yield _normalize(action, pairs, " ".join(seg.split())[:120], "curl", start)


def calls_in_text(text: str, suffix: str) -> list[dict]:
    """All Action API calls in a file's text: URLs, dict literals, curl bodies."""
    calls = []
    for m in API_URL_RE.finditer(text):
        url = m.group(0)
        qs = url.split("?", 1)[1] if "?" in url else ""
        params = parse_query_string(qs) if qs else {}
        calls.append(_normalize(params.get("action", "query") or "query",
                                params, url, "url", m.start()))
    if suffix in DICT_SUFFIXES:
        calls.extend(c for c in _dict_calls(text)
                     if c["action"] not in NON_API_ACTIONS)
    if suffix in CURL_SUFFIXES:
        calls.extend(c for c in _curl_calls(text)
                     if c["action"] not in NON_API_ACTIONS)
    return calls


def iter_calls(skills_dir: Path):
    """Yield (path, call) for every Action API call in the skills tree."""
    for path in sorted(skills_dir.rglob("*")):
        if not path.is_file() or path.suffix not in SKILL_SUFFIXES:
            continue
        if "__pycache__" in path.parts:
            continue
        try:
            text = path.read_text()
        except (OSError, UnicodeDecodeError):
            continue
        for call in calls_in_text(text, path.suffix):
            yield path, call


def new_stats() -> dict:
    return {"calls": 0, "url": 0, "dict": 0, "curl": 0,
            "value_tokens": 0, "value_pairs": set()}


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def module_set(call: dict, surface: dict) -> list[str] | None:
    """Module keys this call touches, or None when they cannot be resolved."""
    module_params = surface.get("module_params")
    action = call["action"]
    if not module_params or action is None:
        return None
    params = call["params"]
    mods = ["main"]
    if action == "query":
        mods.append("query")
        submodules = [k for k in ("prop", "list", "meta", "generator")
                      if params.get(k) is not None]
        if not submodules:
            # a query call that names no submodule says nothing about which
            # module's parameters are legal — fall back to the global union
            return None
        for kind in TOKEN_KEY_KINDS:
            raw = params.get(kind)
            if raw is None:
                continue
            for tok in token_values(raw):
                if not TOKEN_RE.fullmatch(tok) or f"query+{tok}" not in module_params:
                    return None
                mods.append(f"query+{tok}")
        gen = params.get("generator")
        if gen is not None:
            for tok in token_values(gen):
                if not TOKEN_RE.fullmatch(tok):
                    return None          # templated generator
                if f"query+{tok}" in module_params:
                    mods.append(f"query+{tok}")
                elif tok not in (surface.get("query", {}).get("prop", [])
                                 + surface.get("query", {}).get("list", [])):
                    return None
    else:
        key = f"action:{action}"
        if key not in module_params:
            return None
        mods.append(key)
    return mods


def allowed_names(surface: dict, mods: list[str] | None) -> set[str]:
    """Allowed parameter names for a call (per module, or the global union)."""
    module_params = surface.get("module_params") or {}
    if mods is None or not module_params:
        return set(surface.get("params", []))
    names: set[str] = {"formatversion"}      # paraminfo omits it on `main`
    for mod in mods:
        names.update(module_params.get(mod, []))
    return names


def allowed_values(surface: dict, key: str, mods: list[str] | None) -> set:
    """Allowed values for an enumerated parameter, module-aware when needed."""
    per_mod = (surface.get("param_values_by_module") or {}).get(key)
    if per_mod and mods:
        picked: set = set()
        for mod in mods:
            if mod in per_mod:
                picked.update(per_mod[mod])
        if picked:
            return picked
    return set((surface.get("param_values") or {}).get(key, []))


def _brief(values, limit: int = 8) -> str:
    vals = sorted(values)
    head = ", ".join(vals[:limit])
    return head + (", ..." if len(vals) > limit else "")


def check_call(call: dict, surface: dict, rel: str, stats: dict) -> list[str]:
    problems: list[str] = []
    snippet = call["snippet"]
    params = call["params"]
    action = call["action"]

    stats["calls"] += 1
    stats[call["kind"]] = stats.get(call["kind"], 0) + 1

    actions = set(surface["action"])
    query = surface.get("query", {})
    action_props = surface.get("action_props", {})

    if action is not None and action != "query" and action not in actions:
        problems.append(f"{rel}: unknown action={action} -> {snippet}")

    mods = module_set(call, surface)
    names = allowed_names(surface, mods)

    # --- parameter names, per module when the module set is resolvable -----
    if names:
        for key in params:
            if key in TOKEN_KEY_KINDS:
                continue                 # checked below as module tokens
            if not KEY_RE.fullmatch(key):
                continue                 # templated/placeholder
            if key not in names:
                where = f" (action={action})" if mods and action else ""
                problems.append(
                    f"{rel}: unknown Action API parameter '{key}'{where} -> {snippet}")

    # --- prop/list/meta/generator as module tokens -------------------------
    if action in (None, "query"):
        for kind in TOKEN_KEY_KINDS:
            raw = params.get(kind)
            if raw is None:
                continue
            tokens = [t for t in token_values(raw) if TOKEN_RE.fullmatch(t)]
            valid = set(query.get(kind, []))
            for t in tokens:
                if t not in valid:
                    problems.append(
                        f"{rel}: unknown query {kind}={t} (action=query) -> {snippet}")
    elif action is not None:
        raw = params.get("prop")
        if raw is not None:
            tokens = [t for t in token_values(raw) if TOKEN_RE.fullmatch(t)]
            if tokens:
                valid = set(action_props.get(action, []))
                if not valid:
                    problems.append(
                        f"{rel}: prop= with action={action} cannot be verified "
                        f"(no prop registry for it) -> {snippet}")
                else:
                    for t in tokens:
                        if t not in valid:
                            problems.append(
                                f"{rel}: unknown {action} prop={t} -> {snippet}")
        for kind in ("list", "meta"):
            if params.get(kind) is not None:
                problems.append(
                    f"{rel}: {kind}= with non-query action={action} cannot be "
                    f"verified -> {snippet}")

    # --- enumerated parameter values ---------------------------------------
    for key, raw in params.items():
        if key in TOKEN_KEY_KINDS:
            continue                     # token checks above are specific
        if raw is None:
            continue
        allowed = allowed_values(surface, key, mods)
        if not allowed or allowed <= BOOLEAN_VALUES:
            continue
        for tok in token_values(raw):
            if not SAFE_VALUE_RE.fullmatch(tok):
                continue                 # placeholder / free-form value
            stats["value_tokens"] += 1
            stats["value_pairs"].add((key, tok))
            if tok not in allowed:
                problems.append(
                    f"{rel}: unknown value for {key}: '{tok}' "
                    f"(allowed: {_brief(allowed)}) -> {snippet}")

    return problems


def scan_file(path: Path, surface: dict, stats: dict | None = None) -> list[str]:
    """Check one .md/.py/.sh file; return violation strings (deduplicated)."""
    rel = str(path)  # full path; relative_to fails for external test dirs
    if stats is None:
        stats = new_stats()
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError):
        return []
    problems: list[str] = []
    lines = text.splitlines()
    for call in calls_in_text(text, path.suffix):
        line_no = text.count("\n", 0, call.get("offset", 0))
        context = "\n".join(lines[max(0, line_no - 3):line_no + 1])
        if CUE_RE.search(context):
            stats["cue_skipped"] = stats.get("cue_skipped", 0) + 1
            continue
        problems.extend(check_call(call, surface, rel, stats))
    return list(dict.fromkeys(problems))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--surface", type=Path, default=DEFAULT_SURFACE)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    surface = json.loads(args.surface.read_text())
    stats = new_stats()
    all_problems = []
    files = [p for p in sorted(args.skills_dir.rglob("*"))
             if p.is_file() and p.suffix in SKILL_SUFFIXES
             and "__pycache__" not in p.parts]
    for f in files:
        all_problems.extend(scan_file(f, surface, stats))

    if args.json:
        print(json.dumps(all_problems, indent=2))
    else:
        for p in all_problems:
            print(f"  x {p}")
        print(f"\n{len(files)} files scanned, {stats['calls']} Action API calls "
              f"({stats['url']} url, {stats['dict']} dict, {stats['curl']} curl), "
              f"{stats['value_tokens']} value tokens checked across "
              f"{len(stats['value_pairs'])} distinct (key,value) pairs, "
              f"{len(all_problems)} API violation(s).")
    return 1 if all_problems else 0


if __name__ == "__main__":
    sys.exit(main())
