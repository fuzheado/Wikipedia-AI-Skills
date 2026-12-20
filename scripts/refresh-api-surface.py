#!/usr/bin/env python3
"""refresh-api-surface.py — Capture the live Wikimedia Action API module
surface into scripts/api-surface.json (ground truth for verify-api.py).

Sources (all live, all authoritative):
  1. paraminfo main-module `action` parameter — the full top-level action list,
     merged across en.wikipedia.org, www.wikidata.org, commons.wikimedia.org and
     en.wikisource.org (the last for Wikisource-only extension modules such as
     ProofreadPage's prop=proofread)
     (so Wikibase modules like wbgetentities are included)
  2. paraminfo query+NAME — verifies every candidate query submodule
     (prop=/list=/meta=); names that don't exist come back in warnings, so the
     registry only records what the live API actually reports
  3. per-action paraminfo — the `prop` parameter's allowed values for
     non-query actions used with prop= in the skills (e.g. parse: wikitext,
     text, links, ...)
  4. enumerated parameter values — every parameter whose paraminfo `type` is a
     list of allowed values (rvprop, siprop, aiprop, clprop, format,
     generator, action, ...), plus the per-module parameter-name map:
       - `param_values`: flat  param_name -> [allowed values]
       - `param_values_by_module`: {param: {module: [values]}} for the handful
         of names whose allowed values differ between modules (`prop`, `type`,
         `tags`, ...); every other param uses `param_values`
       - `module_params`: module key -> [parameter names in URL spelling]
         with module keys `main`, `query`, `query+<submodule>` and
         `action:<name>`, so verify-api.py checks parameter NAMES per module
         (`action=parse&iiurlwidth=800` is an imageinfo-only parameter) and
         resolves values against the modules the call actually touches

The candidate seed for query submodules = everything the skills use (URL,
python-dict and curl-body calls alike) + a curated core list (stable across
MediaWiki versions). Any token a skill uses that is NOT in the registry is a
violation until the registry is refreshed, mirroring the command-registry model.

All keys added in 4 are additive: `action`, `query`, `action_props` and
`params` keep their original shape and meaning.

Usage:
    python3 scripts/refresh-api-surface.py

Writes: scripts/api-surface.json
"""

import importlib.util
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"
OUT = SCRIPT_DIR / "api-surface.json"
APIS = (
    "https://en.wikipedia.org/w/api.php",
    "https://www.wikidata.org/w/api.php",
    "https://commons.wikimedia.org/w/api.php",
    "https://en.wikisource.org/w/api.php",
)
USER_AGENT = os.environ.get(
    "WIKIMEDIA_USER_AGENT",
    "wikipedia-ai-skills-api-surface/1.0 (https://github.com/fuzheado/Wikipedia-AI-Skills)",
)

# Curated core query submodules (stable across MediaWiki versions). Unioned
# with everything the skills actually use; every name is then verified live.
CORE_PROPS = """info revisions categories categoryinfo images imageinfo duplicatefiles
extlinks extracts fileusage globalusage iwlinks langlinks links linkshere pageimages
pageprops pageviews redirects revisions stubimageinfo templates transcludedin
deletedrevisions description coordinates contributors preloadcontent module wikibase""".split()
CORE_LISTS = """allcategories alldeletedrevisions allfileusages allimages alllinks
allmessages allpages allredirects alltransclusions allusers backlinks blocks
categorymembers deletedrevs embeddedin exturlusage filearchive globalallusers
imageusage iwbacklinks langbacklinks logevents pagepropnames pageswithprop
prefixsearch protectedtitles querypage random recentchanges search tags
usercontribs users watchlist watchlistraw""".split()
CORE_METAS = """siteinfo userinfo tokens globaluserinfo filerepoinfo""".split()

API_URL_RE = re.compile("https?://[^\\s\\)\\]>'\\x22\\x60]*api\\.php[^\\s\\)\\]>'\\x22\\x60]*")
TOKEN_RE = re.compile(r"[a-z][a-z0-9_-]*")

MODULE_CHUNK = 20          # paraminfo modules= limit is 50; 20 is gentle


def fetch_json(api: str, params: dict) -> dict:
    q = urlencode(params)
    url = f"{api}?{q}"
    for attempt in (1, 2):
        req = Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except HTTPError as e:
            if e.code == 429 and attempt == 1:
                time.sleep(2)
                continue
            raise
    raise RuntimeError(f"unreachable: {url}")  # pragma: no cover


def paraminfo_module_list(api: str) -> set[str]:
    """The top-level action list from the main module's action parameter."""
    d = fetch_json(api, {"action": "paraminfo", "modules": "main",
                         "format": "json", "formatversion": "2"})
    for m in d.get("paraminfo", {}).get("modules", []):
        for p in m.get("parameters", []):
            if p.get("name") == "action":
                return set(p.get("type", []))
    return set()


def paraminfo_batch(api: str, names: list[str], prefix: str = "") -> set[str]:
    """Verify names via paraminfo (chunked); return the set that exists."""
    confirmed: set[str] = set()
    names = sorted(set(names))
    for i in range(0, len(names), 40):
        chunk = names[i:i + 40]
        mods = "|".join(f"{prefix}+{n}" if prefix else n for n in chunk)
        try:
            d = fetch_json(api, {"action": "paraminfo", "modules": mods,
                                 "format": "json", "formatversion": "2"})
        except Exception as e:
            print(f"paraminfo call failed for chunk {i} on {api}: {e}", file=sys.stderr)
            continue
        confirmed.update(m["name"] for m in d.get("paraminfo", {}).get("modules", []))
    return confirmed


def module_key(m: dict) -> str:
    """Stable registry key for a paraminfo module record.

    `main`, `query`, `query+<submodule>` for the query tree, and
    `action:<name>` for the top-level action modules (the name `parse` is
    used both as an action and never as a query submodule, but keying them
    apart keeps a future collision from silently merging two modules).
    """
    path = m.get("path") or m.get("name") or ""
    if path.startswith("query+") or path in ("main", "query"):
        return path
    return "action:" + (m.get("name") or path)


def fetch_paraminfo(api: str, modules: list[str]) -> dict[str, dict]:
    """Fetch full paraminfo records (params AND enumerated values) keyed by
    module_key(); polite chunking with one 429 retry per chunk."""
    out: dict[str, dict] = {}
    modules = sorted(set(modules))
    for i in range(0, len(modules), MODULE_CHUNK):
        chunk = modules[i:i + MODULE_CHUNK]
        try:
            d = fetch_json(api, {"action": "paraminfo", "modules": "|".join(chunk),
                                 "format": "json", "formatversion": "2"})
        except Exception as e:
            print(f"paraminfo modules failed for chunk {i} on {api}: {e}",
                  file=sys.stderr)
            continue
        for m in d.get("paraminfo", {}).get("modules", []):
            out[module_key(m)] = m
        time.sleep(0.3)
    return out


def load_verify_api():
    """Import verify-api.py so call extraction lives in exactly one place."""
    spec = importlib.util.spec_from_file_location(
        "verify_api", SCRIPT_DIR / "verify-api.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def skill_api_tokens(skills_dir: Path) -> dict:
    """Which (action, prop/list/meta) tokens do the skills actually use?

    Uses verify-api's extractor so python-dict and curl-body calls (which have
    no api.php URL) seed the registry too.
    """
    vapi = load_verify_api()
    used = {"action": set(), "prop": set(), "list": set(), "meta": set()}
    nonquery_props: dict[str, set[str]] = {}
    for _path, call in vapi.iter_calls(skills_dir):
        action = call["action"] or "query"
        for kind in ("prop", "list", "meta"):
            raw = call["params"].get(kind)
            if raw is None:
                continue
            tokens = {x for x in vapi.token_values(raw) if TOKEN_RE.fullmatch(x)}
            if action == "query":
                used[kind].update(tokens)
            elif kind == "prop":
                nonquery_props.setdefault(action, set()).update(tokens)
        if call["action"]:
            used["action"].add(action)
    used["nonquery_props"] = nonquery_props
    return used


def module_record(m: dict) -> tuple[set[str], dict[str, set]]:
    """(full param names as they appear in a URL, enumerated values by name).

    Prefix handling mirrors query strings: module prefix `rv` -> `rvprop`,
    and a generator variant `grvprop` for every prefixed parameter.
    """
    pref = m.get("prefix") or ""
    names: set[str] = set()
    vals: dict[str, set] = {}
    for p in m.get("parameters", []):
        name = pref + p["name"]
        names.add(name)
        if isinstance(p.get("type"), list):
            vals.setdefault(name, set()).update(p["type"])
        if pref:
            names.add("g" + name)
            if isinstance(p.get("type"), list):
                vals.setdefault("g" + name, set()).update(p["type"])
    return names, vals


def main() -> int:
    print("Capturing API surface from live Wikimedia APIs ...", file=sys.stderr)

    # 1. top-level actions, merged across wikis
    actions: set[str] = set()
    for api in APIS:
        actions |= paraminfo_module_list(api)
    actions.discard("query")

    used = skill_api_tokens(DEFAULT_SKILLS_DIR)
    enwiki = APIS[0]

    # 2. query submodules — enwiki is the baseline, but some modules are
    #    extension-provided and exist only on other wikis (ProofreadPage's
    #    `prop=proofread`/`proofreadinfo`/`list=proofreadpages` are Wikisource-only).
    #    Union the skill-used tokens across every host so those validate too.
    seed_props = used["prop"] | set(CORE_PROPS)
    seed_lists = used["list"] | set(CORE_LISTS)
    seed_metas = used["meta"] | set(CORE_METAS)
    props = paraminfo_batch(enwiki, sorted(seed_props), prefix="query")
    lists = paraminfo_batch(enwiki, sorted(seed_lists), prefix="query")
    metas = paraminfo_batch(enwiki, sorted(seed_metas), prefix="query")
    for api in APIS[1:]:
        props |= paraminfo_batch(api, sorted(used["prop"]), prefix="query")
        lists |= paraminfo_batch(api, sorted(used["list"]), prefix="query")
        metas |= paraminfo_batch(api, sorted(used["meta"]), prefix="query")

    # 3. full paraminfo for every registry module, on every wiki: parameter
    #    names, per-module parameter maps and enumerated values.
    used_actions = sorted(set(used["action"]) | set(used["nonquery_props"]))
    modules_to_fetch = (["main", "query"]
                        + [f"query+{n}" for n in sorted(props | lists | metas)]
                        + used_actions)
    params: set[str] = {"formatversion"}
    param_values: dict[str, set] = {}
    module_params: dict[str, set] = {}
    values_by_module: dict[str, dict[str, set]] = {}
    for api in APIS:
        fetched = fetch_paraminfo(api, modules_to_fetch)
        for key, m in fetched.items():
            names, vals = module_record(m)
            pref = m.get("prefix") or ""
            # global union keeps its original shape: g-prefixed variants for
            # every module, including the unprefixed query module
            for p in m.get("parameters", []):
                params.add(pref + p["name"])
                params.add("g" + pref + p["name"])
            entry = module_params.setdefault(key, set())
            entry.update(names)
            if key == "main":
                entry.add("formatversion")             # paraminfo omits it
            for pname, pvals in vals.items():
                param_values.setdefault(pname, set()).update(pvals)
                values_by_module.setdefault(pname, {}).setdefault(key, set()).update(pvals)

    # only names whose allowed values differ between modules need the map
    param_values_by_module = {}
    for pname, per_mod in sorted(values_by_module.items()):
        distinct = {frozenset(v) for v in per_mod.values()}
        if len(distinct) > 1:
            param_values_by_module[pname] = {
                mod: sorted(v) for mod, v in sorted(per_mod.items())}

    # 4. per-action prop= values for non-query actions used with prop= in skills
    action_props = {}
    for action in sorted(used["nonquery_props"]):
        vals = values_by_module.get("prop", {}).get(f"action:{action}")
        if vals:
            action_props[action] = sorted(vals)

    surface = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generator": "scripts/refresh-api-surface.py",
        "source": "live paraminfo from " + ", ".join(APIS),
        "note": ("Ground-truth Wikimedia Action API surface. Do not edit by hand; "
                 "regenerate with scripts/refresh-api-surface.py."),
        "action": sorted(actions),
        "query": {"prop": sorted(props), "list": sorted(lists), "meta": sorted(metas)},
        "action_props": action_props,
        "params": sorted(params),
        "param_values": {k: sorted(v) for k, v in sorted(param_values.items())},
        "param_values_by_module": param_values_by_module,
        "module_params": {k: sorted(v) for k, v in sorted(module_params.items())},
    }
    OUT.write_text(json.dumps(surface, indent=1, sort_keys=True) + "\n")

    print(f"Surface written to {OUT}", file=sys.stderr)
    print(f"  {len(actions)} top-level action modules (4 wikis)", file=sys.stderr)
    print(f"  query: {len(props)} prop=, {len(lists)} list=, {len(metas)} meta=", file=sys.stderr)
    print(f"  action_props for: {sorted(action_props)}", file=sys.stderr)
    print(f"  {len(params)} Action API parameter names", file=sys.stderr)
    print(f"  {len(param_values)} enumerated parameters, "
          f"{sum(len(v) for v in param_values.values())} allowed values", file=sys.stderr)
    print(f"  {len(param_values_by_module)} module-dependent params: "
          f"{sorted(param_values_by_module)}", file=sys.stderr)
    print(f"  {len(module_params)} modules in per-module parameter map", file=sys.stderr)
    missing = used["action"] - actions - {"query"}
    if missing:
        print(f"  WARNING: skill-used actions not in registry: {sorted(missing)}", file=sys.stderr)
    for kind, used_set in (("prop", used["prop"]), ("list", used["list"]), ("meta", used["meta"])):
        reg = {"prop": props, "list": lists, "meta": metas}[kind]
        miss = used_set - reg
        if miss:
            print(f"  WARNING: skill-used {kind}= tokens not in registry: {sorted(miss)}",
                  file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
