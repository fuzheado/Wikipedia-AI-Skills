#!/usr/bin/env python3
"""refresh-liftwing-surface.py — Probe the LiftWing models cited in the skills
and record which ones exist (scripts/liftwing-surface.json).

LiftWing has no public model-list endpoint and its OpenAPI spec is incomplete
(e.g. `llm-clef-flash` is absent from it), so existence is probed per model:

  * POST /models/<id>:predict with `{}` — an existing model answers 400/422/500
    (validation / runtime), a missing one answers 404
  * GET  /models/<id>/openai/v1/chat/completions — 405 when the model serves
    chat, 404 otherwise

A model counts as present when either route is not 404. Polite: descriptive UA,
>=1s pacing, Retry-After / 5xx backoff.

Usage:
    python3 scripts/refresh-liftwing-surface.py
Writes: scripts/liftwing-surface.json
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"
OUT = SCRIPT_DIR / "liftwing-surface.json"

MODELS_BASE = "https://api.wikimedia.org/service/lw/inference/v1/models/"
MODEL_URL_RE = re.compile(r"/models/([A-Za-z0-9][A-Za-z0-9._:-]*)")
# chat models are often named in tables as `llm-…` without a URL
BACKTICK_LLM_RE = re.compile(r"`(llm-[a-z0-9][a-z0-9.-]*)`")

UA = os.environ.get("WIKIMEDIA_USER_AGENT") or (
    "Wikipedia-AI-Skills/1.0 (https://github.com/fuzheado/Wikipedia-AI-Skills) "
    "refresh-liftwing-surface")


def collect_models(skills_dir: Path) -> dict[str, list[str]]:
    """Model ids cited in the docs: `/models/<id>` occurrences, minus templates
    and non-model path fragments (`decision_models`, `tool_server`, `llm-`)."""
    found: dict[str, set[str]] = {}
    for md in sorted(skills_dir.rglob("*.md")):
        rel = str(md.relative_to(skills_dir.parent))
        text = md.read_text()
        toks = MODEL_URL_RE.findall(text) + BACKTICK_LLM_RE.findall(text)
        for tok in toks:
            mid = tok.split(":")[0].split("/")[0]
            if (not mid or "_" in mid or mid.endswith("-") or mid.startswith("{")
                    or mid.endswith(".sh") or "toolforge" in mid):
                continue
            found.setdefault(mid, set()).add(rel)
    return {k: sorted(v) for k, v in found.items()}


def _request(method: str, url: str, data: bytes | None = None) -> int:
    req = urllib.request.Request(
        url, method=method, data=data,
        headers={"User-Agent": UA, "Content-Type": "application/json"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                wait = float(e.headers.get("Retry-After") or 2 ** attempt + 1)
                print(f" {e.code} on {url.rsplit('/', 1)[-1]} — backing off {wait:.0f}s",
                      file=sys.stderr)
                time.sleep(wait)
                continue
            return e.code
        except urllib.error.URLError:
            time.sleep(2 ** attempt)
    return 0


def probe_model(mid: str) -> dict:
    predict = _request("POST", f"{MODELS_BASE}{mid}:predict", b"{}")
    time.sleep(1.0)
    chat = _request("GET", f"{MODELS_BASE}{mid}/openai/v1/chat/completions")
    return {"predict": predict, "chat": chat,
            "exists": predict != 404 or chat != 404}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    args = ap.parse_args(argv)

    models = collect_models(args.skills_dir)
    print(f"{len(models)} LiftWing model ids cited in the skills", file=sys.stderr)
    surface: dict[str, dict] = {}
    for mid in sorted(models):
        surface[mid] = probe_model(mid)
        flag = "exists" if surface[mid]["exists"] else "NOT FOUND"
        print(f"  {mid:<32} predict={surface[mid]['predict']:<4} "
              f"chat={surface[mid]['chat']:<4} {flag}", file=sys.stderr)
        time.sleep(1.0)

    out = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generator": "scripts/refresh-liftwing-surface.py",
        "source": "live probes: POST /models/<id>:predict {} and GET /models/<id>/openai/v1/chat/completions",
        "user_agent": UA,
        "note": ("Ground truth for LiftWing model ids cited in .claude/skills. "
                 "Regenerate with scripts/refresh-liftwing-surface.py; "
                 "verify-liftwing-models.py checks the docs against it offline."),
        "models": surface,
    }
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    missing = sorted(k for k, v in surface.items() if not v["exists"])
    print(f"Registry written to {OUT}", file=sys.stderr)
    print(f" {len(surface)} models probed, {len(missing)} missing: {missing}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
