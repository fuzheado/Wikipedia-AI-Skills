#!/usr/bin/env python3
"""refresh-phabricator-snapshot.py — Build the ground-truth snapshot for the
Phabricator task ids cited in the skills (scripts/phabricator-snapshot.json).

Every `T…` task id in `.claude/skills/**/*.{md,py,sh,json}` is looked up and
recorded with whether the task exists and its title, so `verify-phabricator-ids.py`
can check the docs offline afterwards.

How existence is verified (live, at refresh time):

  * Preferred: the public Maniphest API
    (`https://phabricator.wikimedia.org/api/maniphest.search` with
    `constraints[ids][]=<id>`). It answers `ERR-INVALID-AUTH` to anonymous
    callers on Wikimedia's Phabricator, so it is only used when a Conduit
    token is supplied via `PHABRICATOR_TOKEN` (never hard-coded).
  * Fallback (the default here): fetch the public task page
    `https://phabricator.wikimedia.org/T<id>` and treat an HTTP 404 (or a body
    carrying "No such task" / "Task not found") as a missing task. A 200 with
    the task title in `<title>` is recorded as existing.

The snapshot records which method built it (`method`, `api_authenticated`), the
fetch date and the operator, so a reader can tell whether existence was
verified against the API or the HTML fallback.

Polite by construction: descriptive User-Agent, >=1s pacing between requests by
default, one retry on 429.

Usage:
    python3 scripts/refresh-phabricator-snapshot.py
    python3 scripts/refresh-phabricator-snapshot.py --dry-run   # list ids only
    PHABRICATOR_TOKEN=api-... python3 scripts/refresh-phabricator-snapshot.py
Writes: scripts/phabricator-snapshot.json
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"
OUT = SCRIPT_DIR / "phabricator-snapshot.json"

PHAB = "https://phabricator.wikimedia.org"
TASK_URL = PHAB + "/T{id}"
API_URL = PHAB + "/api/maniphest.search"

# Task ids are T followed by digits. Three digits minimum keeps prose tokens
# like `T0` out while covering the oldest tasks in the corpus.
ID_RE = re.compile(r"\b(T[1-9]\d{2,8})\b")
SCAN_SUFFIXES = {".md", ".py", ".sh", ".json"}
SKIP_DIR_NAMES = {"__pycache__", ".git", "node_modules"}

UA = os.environ.get("WIKIMEDIA_USER_AGENT") or (
    "HermesAgent/1.0 (https://en.wikipedia.org/wiki/User:Fuzheado) wais-audit/1.0")

TITLE_RE = re.compile(r"<title>(.*?)</title>", re.S | re.I)
MISSING_BODY_MARKERS = ("no such task", "task not found", "does not exist")


def iter_files(skills_dir: Path):
    """Every scannable skill file: docs and shipped code/data alike."""
    for path in sorted(skills_dir.rglob("*")):
        if not path.is_file() or path.suffix not in SCAN_SUFFIXES:
            continue
        if any(part in SKIP_DIR_NAMES for part in path.parts):
            continue
        yield path


def collect_ids(skills_dir: Path) -> list[str]:
    ids: set[str] = set()
    for path in iter_files(skills_dir):
        text = path.read_text(encoding="utf-8", errors="replace")
        ids.update(ID_RE.findall(text))
    return sorted(ids)


def _request(url: str, data: bytes | None = None):
    """Open *url*, retrying once on 429 (Retry-After honoured)."""
    for attempt in range(2):
        req = urllib.request.Request(url, data=data, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt == 0:
                wait = float(e.headers.get("Retry-After") or 5)
                print(f" 429 — backing off {wait:.0f}s", file=sys.stderr)
                time.sleep(wait)
                continue
            return e.code, e.read()
    raise SystemExit("unreachable")


def _title(html: str, task_id: str) -> str:
    m = TITLE_RE.search(html)
    if not m:
        return ""
    title = " ".join(m.group(1).split())
    # Phabricator renders "⚓ T12345 the task title"
    title = re.sub(r"^[^\w]*\s*" + re.escape(task_id) + r"\s*", "", title)
    return title.strip()


def fetch_html(task_id: str) -> dict:
    """Fallback probe: 404 (or a 'no such task' body) means absent."""
    status, body = _request(TASK_URL.format(id=task_id.lstrip("T")))
    text = body.decode("utf-8", errors="replace")
    if status == 404:
        return {"missing": True, "http_status": status}
    if status != 200:
        raise SystemExit(f"unexpected HTTP {status} fetching {task_id}")
    title = _title(text, task_id)
    # A 200 without the task id in <title> is only "missing" when the page is
    # Phabricator's not-found page. Never scan the whole body for "does not
    # exist": task sidebars link to unrelated tasks whose titles say it.
    title_tag = TITLE_RE.search(text)
    raw_title = title_tag.group(1) if title_tag else ""
    if task_id not in raw_title and any(m in text[:5000].lower()
                                        for m in MISSING_BODY_MARKERS):
        return {"missing": True, "http_status": status}
    return {"title": title, "http_status": status}


def fetch_api(ids: list[str], token: str) -> dict[str, dict]:
    """Ask Maniphest for *ids* in one request (requires a Conduit token)."""
    form = {"api.token": token}
    for i, tid in enumerate(ids):
        form[f"constraints[ids][{i}]"] = tid.lstrip("T")
    form["limit"] = str(len(ids))
    status, body = _request(API_URL, data=urllib.parse.urlencode(form).encode())
    if status != 200:
        raise SystemExit(f"maniphest.search failed: HTTP {status} {body[:200]!r}")
    payload = json.loads(body)
    if payload.get("error_code"):
        raise SystemExit(f"maniphest.search error: {payload.get('error_code')} "
                         f"{payload.get('error_info')}")
    found = {}
    for item in (payload.get("result") or {}).get("data") or []:
        tid = f"T{item.get('id')}"
        found[tid] = {"title": (item.get("fields") or {}).get("name", ""),
                      "http_status": 200}
    out = {}
    for tid in ids:
        out[tid] = found.get(tid, {"missing": True, "http_status": 200})
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    ap.add_argument("--delay", type=float, default=1.0,
                    help="seconds between HTML requests (default 1.0)")
    ap.add_argument("--dry-run", action="store_true",
                    help="list the ids found, do not contact Phabricator")
    args = ap.parse_args(argv)

    ids = collect_ids(args.skills_dir)
    print(f"{len(ids)} distinct Phabricator task ids in {args.skills_dir}",
          file=sys.stderr)
    if args.dry_run:
        print(" ".join(ids))
        return 0

    token = os.environ.get("PHABRICATOR_TOKEN", "").strip()
    results: dict[str, dict] = {}

    if token:
        method = "maniphest.search API (authenticated)"
        for batch_start in range(0, len(ids), 100):
            batch = ids[batch_start:batch_start + 100]
            results.update(fetch_api(batch, token))
            if batch_start + 100 < len(ids):
                time.sleep(args.delay)
    else:
        method = ("HTML fallback (maniphest.search requires auth; fetched "
                  "https://phabricator.wikimedia.org/T<id>)")
        for i, tid in enumerate(ids, 1):
            results[tid] = fetch_html(tid)
            print(f" [{i}/{len(ids)}] {tid}: "
                  + ("missing" if results[tid].get("missing")
                     else results[tid].get("title", "")[:60]), file=sys.stderr)
            if i < len(ids):
                time.sleep(args.delay)

    snapshot = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generator": "scripts/refresh-phabricator-snapshot.py",
        "source": ("phabricator.wikimedia.org — maniphest.search when an "
                   "api.token is available, else the public task page "
                   "https://phabricator.wikimedia.org/T<id>"),
        "method": method,
        "api_authenticated": bool(token),
        "user_agent": UA,
        "note": ("Ground truth for T-ids cited in .claude/skills. Existence was "
                 "verified live at generated_at; verify-phabricator-ids.py "
                 "checks the docs against this snapshot offline."),
        "ids": {k: results[k] for k in sorted(results)},
    }
    OUT.write_text(json.dumps(snapshot, indent=1, sort_keys=True) + "\n")
    missing = [k for k, v in results.items() if v.get("missing")]
    print(f"Snapshot written to {OUT}", file=sys.stderr)
    print(f" {len(results)} ids recorded, {len(missing)} missing"
          + (f": {missing}" if missing else ""), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
