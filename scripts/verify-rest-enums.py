#!/usr/bin/env python3
"""verify-rest-enums.py — Check AQS REST endpoint paths and parameter values in the
skills against the ground truth in scripts/rest-surface.json.

Complements verify-api.py, which only covers Action API module/property names
(URLs containing api.php). This covers the metrics half of the surface:

  1. ENDPOINT PATHS — a `…/api/rest_v1/metrics/<module>/…` URL or a bare
     `GET /metrics/<module>/…` path must match a path template from the live
     AQS OpenAPI specs. An unknown module (`/metrics/pagevews/…`), an unknown
     endpoint (`/metrics/pageviews/top-by-ec/…`), or a truncated concrete
     endpoint (`/metrics/pageviews/top`, which is not itself a served path —
     only its longer template is) is a violation. A bare module base URL such
     as `/metrics/pageviews/` is still legal because it is a base prefix, not
     a claimed endpoint.

  2. PARAMETER VALUES — a value the live service answers with HTTP 400 must not
     appear in an enumeration of accepted values. The enums are probed live by
     refresh-rest-surface.py, so the check itself is offline. This is the
     cross-API trap that prose invites: `agent=automated` is valid for
     pageviews, `agent_type=automated` is a 400 for mediarequests.

SCOPE / LIMITS — read before extending:

  * Only the AQS `/metrics/` family is path-checked. The core REST endpoints
    (`/page/…`, `/transform/…`) are NOT checked here: `/w/rest_v1/` and the
    api.wikimedia.org gateway expose different sets, so checking core paths
    against one spec produces mostly false positives. Giving the gateway its own
    surface file is the right next step, not widening this one.
  * Paths that exist as HTTP 200 are never flagged, only paths absent from the
    surface — a module base URL (two path segments, `/metrics/<module>`) is
    treated as a legal prefix.
  * Known non-findings, deliberately skipped: `.json` spec/doc links, elided
    paths containing `…`, and lines that merely warn about a bad value
    ("no automated", "HTTP 400", "invalid", "never", "only", …). The warning
    cue is only honoured in a short window around the matched value, so a
    warning elsewhere on a long line cannot hide a real misuse.
  * One known false-positive class: a bare `POST /v2/…`-style path for a
    *non-Wikimedia* API quoted in a cross-API comparison table is resolved
    against the AQS module the file also mentions. Filtering it needs a host
    allow-list for other APIs, which is a separate piece of work.
  * A violation means "not in the surface", never "the skill is wrong" — a new
    legitimate endpoint fails until `refresh-rest-surface.py` is re-run. That is
    the intended direction: surface files are refreshed, skills are edited.

Offline: no network in CI. Refresh the surface with
`python3 scripts/refresh-rest-surface.py`.

Usage:
    python3 scripts/verify-rest-enums.py
    python3 scripts/verify-rest-enums.py --json
    python3 scripts/verify-rest-enums.py --skills-dir .claude/skills

Exit codes: 0 = clean, 1 = violations found.
"""
import argparse
import json
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SURFACE = SCRIPT_DIR / "rest-surface.json"
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"

URL_RE = re.compile(r"https?://[^\s)\]`\"'<>]*api/rest_v1/metrics/[^\s)\]`\"'<>]*")
BARE_RE = re.compile(r"`?(?:GET|POST)\s+(/[^\s`\)\]\"']*)")
PLACEHOLDER_RE = re.compile(r"\{[^/{}]+\}")
CUE_RE = re.compile(r"\b400\b|invalid|not a valid|reject|does not exist|no such|retired|deprecated"
                    r"|no\s+`?\s*automated|never|only|unlike|heuristic", re.I)
EXT = (".md", ".sh", ".py", ".json", ".txt")
# First path segments that belong to a different API (core REST, Action API) and are
# therefore never candidates for an AQS /metrics/ module path.
CORE_FIRST = {"page", "transform", "data", "feed", "w", "wiki", "api", "rest_v1", "core"}


def template_regex(tmpl: str) -> str:
    parts = [r"[^/]+" if (s.startswith("{") and s.endswith("}")) else re.escape(s)
             for s in tmpl.strip("/").split("/")]
    return "^/" + "/".join(parts) + "/?$"


def normalise(path: str) -> str:
    path = path.split("?", 1)[0].split("#", 1)[0]
    path = re.sub(r"\$\{[^}]*\}|\$[A-Za-z_][A-Za-z0-9_]*|<[^>]*>", "X", path)  # $VAR, ${VAR}, <x>
    return "/" + PLACEHOLDER_RE.sub("X", re.sub(r"/{2,}", "/", path)).strip("/")


def seg_ok(seg: str, tseg: str) -> bool:
    """A template segment that is a placeholder matches anything."""
    return (tseg.startswith("{") and tseg.endswith("}")) or seg == tseg


def is_prefix_of_template(segs, template_segs) -> bool:
    return len(segs) <= len(template_segs) and all(seg_ok(s, t)
                                                   for s, t in zip(segs, template_segs))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--surface", default=str(DEFAULT_SURFACE))
    ap.add_argument("--skills-dir", default=str(DEFAULT_SKILLS_DIR))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    surface = json.loads(Path(args.surface).read_text())
    metrics_templates = [t for t in surface.get("paths", []) if t.startswith("/metrics/")]
    compiled = [(t, re.compile(template_regex(t)), t.strip("/").split("/")) for t in metrics_templates]
    modules = {t.strip("/").split("/")[1] for t in metrics_templates}

    violations, checked = [], 0
    root = Path(args.skills_dir)
    files = [f for f in sorted(root.rglob("*"))
             if f.is_file() and f.suffix.lower() in EXT
             and not any(part.startswith(".") for part in f.relative_to(root).parts[:-1])]

    for f in files:
        rel = str(f.relative_to(REPO_ROOT)) if str(f).startswith(str(REPO_ROOT)) else str(f)
        for lineno, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
            cands = []
            for m in URL_RE.finditer(line):
                cands.append(m.group(0).split("/api/rest_v1/", 1)[1])
            for m in BARE_RE.finditer(line):
                cands.append(m.group(1))
            for raw in cands:
                if raw.rstrip("/").endswith(".json"):
                    continue  # a spec/doc link, not an endpoint
                if "..." in raw or "…" in raw:
                    continue  # an elided path ("…/metrics/pageviews/…"), not a concrete endpoint
                cand = normalise(raw)
                segs = cand.strip("/").split("/")
                if segs[0] == "metrics":
                    if len(segs) < 2 or not segs[1]:
                        continue  # the `/metrics/` root itself is a base URL
                    module = segs[1]
                    if module not in modules:
                        checked += 1
                        violations.append({"file": rel, "line": lineno, "kind": "unknown-module",
                                           "module": module, "value": cand,
                                           "text": line.strip()[:170]})
                        continue
                    if len(segs) == 2:
                        # `/metrics/<module>` is the module's base URL — a legal prefix.
                        checked += 1
                        continue
                    checked += 1
                    # Concrete endpoint paths must match a template exactly; a
                    # segment-prefix of a template (e.g. /metrics/pageviews/top)
                    # is not itself served.
                    if any(rx.match(cand) for _, rx, _ in compiled):
                        continue
                    violations.append({"file": rel, "line": lineno, "kind": "unknown-path",
                                       "value": cand, "text": line.strip()[:170]})
                    continue
                # A relative endpoint path (`GET /top-by-ec/{project}/…`) names the module
                # implicitly: resolve it against the modules the file itself mentions.
                first = segs[0]
                if first in CORE_FIRST or not first:
                    continue  # a core REST (/page/…) or Action API (/w/…) path — not this check
                mods = re.findall(r"/metrics/([a-z-]+)", f.read_text(errors="replace")) or \
                    [m for m in modules if m in f.parts[-3] or m in rel]
                mods = [m for m in dict.fromkeys(mods) if m in modules]
                if not mods:
                    continue
                hit = False
                for mod in mods:
                    trial = normalise(f"/metrics/{mod}/{cand.strip('/')}")
                    checked += 1
                    if any(rx.match(trial) for _, rx, _ in compiled):
                        hit = True
                        break
                if not hit:
                    violations.append({"file": rel, "line": lineno, "kind": "unknown-path",
                                       "value": cand, "text": line.strip()[:170]})

    for key, info in (surface.get("params") or {}).items():
        pname = key.split(":", 1)[1]
        names = {pname, pname.replace("_", "-")}
        invalid = info.get("invalid") or {}
        valid = info.get("valid") or []
        if not invalid:
            continue
        for f in files:
            if f.suffix.lower() not in (".md", ".sh", ".py"):
                continue
            rel = str(f.relative_to(REPO_ROOT)) if str(f).startswith(str(REPO_ROOT)) else str(f)
            for lineno, line in enumerate(f.read_text(errors="replace").splitlines(), 1):
                low = line.lower()
                name_rx = re.compile(r"(?<![a-z0-9_-])(" + "|".join(map(re.escape, sorted(names))) + r")(?![a-z0-9_-])`?\s*[=∈:(|/]")
                m = name_rx.search(low)
                if not m:
                    continue
                window = low[m.start():m.start() + 90]
                # only an enumeration context counts: a valid value must sit beside the
                # parameter name, otherwise this is prose about traffic in general
                if not any(re.search(r"(?<![a-z0-9_-])" + re.escape(v) + r"(?![a-z0-9_-])", window) for v in valid):
                    continue
                # Warning cues only excuse a value when they sit in a short window
                # around the parameter/value, not anywhere on the whole line.
                cue_window = low[max(0, m.start() - 20):m.end() + 120]
                if CUE_RE.search(cue_window):
                    continue
                for bad, code in invalid.items():
                    if re.search(r"(?<![a-z0-9_-])" + re.escape(bad) + r"(?![a-z0-9_-])", window):
                        violations.append({"file": rel, "line": lineno, "kind": "invalid-value",
                                           "param": pname, "value": bad, "http_status": code,
                                           "text": line.strip()[:170]})

    if args.json:
        print(json.dumps({"violations": violations, "count": len(violations),
                          "paths_checked": checked, "templates": len(metrics_templates)}, indent=1))
    elif not violations:
        print(f"verify-rest-enums: clean — {checked} AQS path references checked against "
              f"{len(metrics_templates)} live templates; "
              f"{len(surface.get('params', {}))} probed parameter sets")
    else:
        print(f"verify-rest-enums: {len(violations)} violation(s) "
              f"({checked} AQS path references checked)\n")
        for v in violations:
            if v["kind"] == "unknown-module":
                print(f"  {v['file']}:{v['line']}  unknown AQS module: {v['module']} ({v['value']})")
            elif v["kind"] == "unknown-path":
                print(f"  {v['file']}:{v['line']}  unknown endpoint: {v['value']}")
            else:
                print(f"  {v['file']}:{v['line']}  {v['param']}={v['value']} -> HTTP {v['http_status']}")
            print(f"      | {v['text']}")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
