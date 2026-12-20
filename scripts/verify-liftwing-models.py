#!/usr/bin/env python3
"""verify-liftwing-models.py — Check every LiftWing model id cited in the skills
against the probed snapshot (scripts/liftwing-surface.json).

Catches two classes:

  * the "retired model" class — a documented id like `/models/readability:predict`
    that has since been removed (404 on every route) keeps shipping as a working
    example
  * the "wrong route" class — since the move to LLMInferenceService, `:predict`
    answers 404 for the general-purpose and safeguard LLMs while the chat route
    works, and `llm-clef-omni` exists only on `/openai/v1/systemone`. A doc that
    shows `:predict` for a chat-only model is wrong even though the id is alive.

Offline: the snapshot is produced by scripts/refresh-liftwing-surface.py, which
records the HTTP code AND the list of routes that answer per model.

Checks:
  1. every model id in a `/models/<id>` URL is present in the snapshot
  2. models the snapshot marks not found (404 on every probed route) are violations
  3. a documented route the snapshot marks 404 is a violation, unless the line
     states the 404 itself or carries the marker `liftwing-route-allow`
  4. (warning only) the snapshot is not older than --max-age-days

Usage:
    python3 scripts/verify-liftwing-models.py
    python3 scripts/verify-liftwing-models.py --json
    python3 scripts/verify-liftwing-models.py --max-age-days 0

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
DEFAULT_SURFACE = SCRIPT_DIR / "liftwing-surface.json"

MODEL_URL_RE = re.compile(r"/models/([A-Za-z0-9][A-Za-z0-9._:-]*)")
# Models known to be gone from LiftWing, kept in the docs only as a marked
# "404 since" note. A live probe still reports them missing; remove an entry
# here if the model returns.
KNOWN_RETIRED = {"readability", "article-descriptions"}
# chat models are often named in tables as `llm-…` without a URL
BACKTICK_LLM_RE = re.compile(r"`(llm-[a-z0-9][a-z0-9.-]*)`")
# a documented route: /models/<id>:predict , /models/<id>/openai/v1/<route>
ROUTE_URL_RE = re.compile(
    r"/models/([A-Za-z0-9][A-Za-z0-9._-]*)(?::(predict)|/openai/v1/(chat/completions|systemone))")
ROUTE_ALLOW = "liftwing-route-allow"
# deployment namespaces that look like model ids
NAMESPACE_IDS = {"llm-batch", "llm-experimental"}
# a line that states the route is gone is documentation, not a stale example
GONE_RE = re.compile(r"\b404\b|removed|no longer|not served|gone", re.I)


def collect_models(skills_dir: Path) -> dict[str, list[str]]:
    found: dict[str, set[str]] = {}
    for md in sorted(skills_dir.rglob("*.md")):
        rel = str(md.relative_to(skills_dir.parent))
        text = md.read_text()
        toks = MODEL_URL_RE.findall(text) + BACKTICK_LLM_RE.findall(text)
        for tok in toks:
            mid = tok.split(":")[0].split("/")[0]
            if (not mid or "_" in mid or mid.endswith("-") or mid.startswith("{")
                    or mid.endswith(".sh") or "toolforge" in mid
                    or mid in NAMESPACE_IDS):   # `llm-batch` is a namespace, not a model
                continue
            found.setdefault(mid, set()).add(rel)
    return {k: sorted(v) for k, v in found.items()}


def check(surface: dict, cited: dict[str, list[str]]) -> list[dict]:
    models = surface.get("models", {})
    problems: list[dict] = []
    for mid, files in sorted(cited.items()):
        where = files[0] + (f" (+{len(files) - 1} more)" if len(files) > 1 else "")
        rec = models.get(mid)
        if rec is None:
            problems.append({"model": mid, "file": where,
                             "reason": "not in liftwing-surface (run scripts/refresh-liftwing-surface.py)"})
        elif not rec.get("exists") and mid not in KNOWN_RETIRED:
            problems.append({"model": mid, "file": where,
                             "reason": "404 on every probed LiftWing route — retired or never deployed?"})
    return problems


def check_route_claims(surface: dict, skills_dir: Path) -> list[dict]:
    """A documented route must be one the snapshot says answers.

    `/models/llm-qwen3-14b:predict` is stale: `:predict` is 404 for the
    general-purpose and safeguard LLMs since the LLMInferenceService move while
    `/openai/v1/chat/completions` works. Lines that state the 404 themselves, or
    carry the `liftwing-route-allow` marker, are documentation and pass.
    """
    models = surface.get("models", {})
    problems: list[dict] = []
    for md in sorted(skills_dir.rglob("*.md")):
        rel = str(md.relative_to(skills_dir.parent))
        for lineno, line in enumerate(md.read_text().splitlines(), 1):
            if ROUTE_ALLOW in line or GONE_RE.search(line):
                continue
            for mid, predict, openai in ROUTE_URL_RE.findall(line):
                rec = models.get(mid)
                if not rec or mid in KNOWN_RETIRED:
                    continue
                route = "predict" if predict else ("chat" if openai.startswith("chat") else "systemone")
                code = rec.get(route)
                if code is not None and code == 404:
                    problems.append({
                        "model": mid, "file": f"{rel}:{lineno}", "route": route,
                        "reason": (f"documents the '{route}' route, but the snapshot says 404 "
                                   f"(answering routes: {rec.get('routes') or 'none'}); "
                                   f"add '{ROUTE_ALLOW}' with a reason if the mention is deliberate")})
    return problems


def surface_age_days(surface: dict) -> int | None:
    ts = surface.get("generated_at")
    if not ts:
        return None
    try:
        when = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - when).days


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--surface", type=Path, default=DEFAULT_SURFACE)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--max-age-days", type=int, default=180,
                    help="warn when the snapshot is older than N days (0 = disable)")
    args = ap.parse_args(argv)

    surface = json.loads(args.surface.read_text())
    age = surface_age_days(surface)
    if args.max_age_days and age is not None and age > args.max_age_days:
        print(f"WARNING: liftwing surface is {age} days old — run "
              f"scripts/refresh-liftwing-surface.py (last: {surface.get('generated_at')})",
              file=sys.stderr)

    cited = collect_models(args.skills_dir)
    problems = check(surface, cited) + check_route_claims(surface, args.skills_dir)

    if args.json:
        print(json.dumps(problems, indent=2))
    else:
        for p in problems:
            print(f"  x {p['model']} ({p['file']}): {p['reason']}")
        md_count = len(list(args.skills_dir.rglob("*.md")))
        route_claims = len(ROUTE_URL_RE.findall(
            "\n".join(m.read_text() for m in args.skills_dir.rglob("*.md"))))
        print(f"\n{md_count} skill files scanned, {len(cited)} models cited, "
              f"{route_claims} documented route URL(s), "
              f"{len(problems)} violation(s) found.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
