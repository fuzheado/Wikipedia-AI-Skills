#!/usr/bin/env python3
"""refresh-template-snapshot.py — Build the ground-truth snapshot for the
wikitext templates documented in the skills (scripts/template-snapshot.json).

Every `{{Name}}` / `{{Name|…}}` reference in `.claude/skills/**/*.md` is
extracted and looked up as `Template:<Name>` on the wikis the skills cover:
en.wikipedia.org, commons.wikimedia.org, en.wiktionary.org, en.wikisource.org,
en.wikivoyage.org, meta.wikimedia.org and www.mediawiki.org. Batched
`action=query&titles=Template:…&redirects=1` calls (50 titles per request).

Why several wikis: the skills document templates for Wikipedia, Commons,
Wiktionary, Wikisource and Wikivoyage, plus Meta templates used in page-layout
examples — `{{information}}`/`{{Flickrreview}}` are Commons templates and
`{{trans-top}}` is a Wiktionary template, neither of which exists on enwiki.
A template counts as existing when it exists on at least one of these wikis;
the snapshot records which ones (`found_on`).

The page titles are queried as documented (only whitespace collapsed and
underscores turned into spaces) and resolved through the API's own
`normalized`/`redirects` maps, because case rules differ per wiki:
en.wiktionary is first-letter case-sensitive (`Template:trans-top` exists,
`Template:Trans-top` does not), while en.wikipedia uppercases the first letter.

Extraction deliberately skips: `{{{parameters}}}`, parser functions (`#if:`),
magic words (`{{FULLPAGENAME}}`), code placeholders (`{{param}}`,
`{{YourTemplateName}}`, `{{Infobox ...}}`), language codes and tokens carrying
markup characters.

Usage:
    python3 scripts/refresh-template-snapshot.py
    python3 scripts/refresh-template-snapshot.py --dry-run   # list names only
Writes: scripts/template-snapshot.json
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
OUT = SCRIPT_DIR / "template-snapshot.json"

WIKIS = [
    "en.wikipedia.org",
    "commons.wikimedia.org",
    "en.wiktionary.org",
    "en.wikisource.org",
    "en.wikivoyage.org",
    "meta.wikimedia.org",
    "www.mediawiki.org",
]
BATCH = 50
UA = os.environ.get("WIKIMEDIA_USER_AGENT") or (
    "HermesAgent/1.0 (https://en.wikipedia.org/wiki/User:Fuzheado) wais-audit/1.0")

# {{Name}} or {{Name|...}} — never the inside of a triple-brace parameter.
TOKEN_RE = re.compile(r"(?<!\{)\{\{(?!\{)([^{}|]+?)(?:\||\}\})(?!\})")
BAD_CHARS = set("\\`()\"'=<>%$#&;!*~[]{}@^")

# Parser variables and magic words that look like templates.
MAGIC = {
    "FULLPAGENAME", "FULLPAGENAMEE", "PAGENAME", "PAGENAMEE", "BASEPAGENAME",
    "BASEPAGENAMEE", "SUBPAGENAME", "SUBPAGENAMEE", "ARTICLEPAGENAME",
    "ARTICLEPAGENAMEE", "SUBJECTPAGENAME", "SUBJECTPAGENAMEE", "TALKPAGENAME",
    "TALKPAGENAMEE", "NAMESPACE", "NAMESPACEE", "NAMESPACENUMBER",
    "TRANSLATABLEPAGE", "TRANSLATIONLANGUAGE", "CONTENTLANGUAGE", "CONTENTLANG",
    "SITENAME", "REVISIONID", "REVISIONUSER", "REVISIONYEAR", "REVISIONMONTH",
    "REVISIONMONTH1", "REVISIONDAY", "REVISIONDAY2", "REVISIONTIMESTAMP",
    "CURRENTYEAR", "CURRENTDAY", "CURRENTDAY2", "CURRENTDAYNAME", "CURRENTDOW",
    "CURRENTHOUR", "CURRENTMONTH", "CURRENTMONTH1", "CURRENTMONTHABBREV",
    "CURRENTMONTHNAME", "CURRENTTIME", "CURRENTTIMESTAMP", "CURRENTWEEK",
    "LOCALYEAR", "LOCALDAY", "LOCALDAY2", "LOCALDAYNAME", "LOCALDOW", "LOCALHOUR",
    "LOCALMONTH", "LOCALMONTHABBREV", "LOCALMONTHNAME", "LOCALTIME",
    "LOCALTIMESTAMP", "LOCALWEEK", "DEFAULTSORT", "PAGEID", "SCRIPTPATH",
    "SERVER", "SERVERNAME", "NUMBEROFARTICLES", "NUMBEROFFILES",
    "NUMBEROFPAGES", "NUMBEROFUSERS", "NUMBEROFADMINS", "NUMBEROFACTIVEUSERS",
    "CATEGORIES", "TIMESTAMP", "EXECUTION_ORDER",
}

# Generic placeholder names used in syntax examples, not real template claims.
PLACEHOLDERS = {
    "template", "param", "parameter", "params", "value", "url", "title", "name",
    "key", "type", "size", "label", "content", "location", "image", "caption",
    "style", "message", "result", "status", "groupname", "hostname", "linktitle",
    "tool_name", "param_name", "named_param", "profile.username", "show_join",
    "g.dir", "g.lang", "yourtemplatename", "templatename", "template name",
    "status_template", "infobox ...", "infobox...", "cite ...", "wikiproject ...",
    "wikiproject...", "wikiproject projectname",
    "some template that should not be translated", "some other template",
    "not a template call", "this is not a template", "complex template",
    "unknown", "example", "foo", "todo", "tbd",
}
LANG_CODE_RE = re.compile(r"^[a-z]{2,3}(-[a-z]+)?$")


def iter_files(skills_dir: Path):
    for path in sorted(skills_dir.rglob("*.md")):
        if any(part in {"__pycache__", ".git", "node_modules"} for part in path.parts):
            continue
        yield path


def extract_names(text: str) -> set[str]:
    """Documented template names in one markdown file."""
    out: set[str] = set()
    for m in TOKEN_RE.finditer(text):
        raw = " ".join(m.group(1).split())
        if not raw or len(raw) < 2 or len(raw) > 60:
            continue
        if raw.startswith("#") or ":" in raw or "..." in raw or raw.endswith("."):
            continue
        if any(ch in BAD_CHARS for ch in raw):
            continue
        if raw.upper() == raw and "_" in raw and re.fullmatch(r"[A-Z0-9_]+", raw):
            continue  # parser variable / magic word / code placeholder
        if raw in MAGIC or raw.upper() in MAGIC:
            continue
        if raw.lower() in PLACEHOLDERS:
            continue
        if raw.lower().startswith(("some ", "your", "my ", "example")):
            continue
        if LANG_CODE_RE.match(raw):
            continue
        if raw.lower().endswith(" template") or raw.lower().endswith("name"):
            continue
        key = re.sub(r"\s+", " ", raw.replace("_", " ")).strip()
        out.add(key)
    return out


def collect_names(skills_dir: Path) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for path in iter_files(skills_dir):
        rel = str(path.relative_to(skills_dir.parent))
        for name in extract_names(path.read_text(encoding="utf-8", errors="replace")):
            found.setdefault(name, []).append(rel)
    return found


def _get(host: str, params: dict) -> dict:
    url = f"https://{host}/w/api.php?" + urllib.parse.urlencode(params)
    for attempt in range(5):
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504):
                time.sleep(float(e.headers.get("Retry-After") or 2 ** attempt + 1))
                continue
            raise
        except urllib.error.URLError:
            time.sleep(2 ** attempt)
    raise SystemExit(f"template lookup failed after retries: {host}?{url[:120]}")


def query_batch(host: str, names: list[str], depth: int = 0) -> dict[str, bool]:
    """Return {name: exists} for one batch on one wiki."""
    data = _get(host, {
        "action": "query", "titles": "|".join("Template:" + n for n in names),
        "redirects": "1", "format": "json", "formatversion": "2", "maxlag": "5"})
    if data.get("error") and data["error"].get("code") == "maxlag" and depth < 3:
        time.sleep(5)
        return query_batch(host, names, depth + 1)
    query = data.get("query", {})
    norm = {n["from"]: n["to"] for n in query.get("normalized", [])}
    redir = {n["from"]: n["to"] for n in query.get("redirects", [])}
    pages = {p["title"]: p for p in query.get("pages", [])}
    out = {}
    for name in names:
        key = "Template:" + name
        key = norm.get(key, key)
        for _ in range(5):
            if key in redir:
                key = redir[key]
            else:
                break
        page = pages.get(key)
        out[name] = bool(page) and not page.get("missing")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    ap.add_argument("--delay", type=float, default=0.5,
                    help="seconds between requests (default 0.5)")
    ap.add_argument("--dry-run", action="store_true",
                    help="list the names found, do not contact the wikis")
    args = ap.parse_args(argv)

    found = collect_names(args.skills_dir)
    names = sorted(found)
    print(f"{len(names)} distinct template names in {args.skills_dir}", file=sys.stderr)
    if args.dry_run:
        print("\n".join(names))
        return 0

    results: dict[str, dict] = {n: {"found_on": [], "existing": False} for n in names}
    for host in WIKIS:
        print(f" querying {host} …", file=sys.stderr)
        for i in range(0, len(names), BATCH):
            batch = names[i:i + BATCH]
            hits = query_batch(host, batch)
            for name, exists in hits.items():
                if exists:
                    results[name]["found_on"].append(host)
                    results[name]["existing"] = True
            if i + BATCH < len(names):
                time.sleep(args.delay)

    snapshot = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generator": "scripts/refresh-template-snapshot.py",
        "source": ("MediaWiki Action API action=query&titles=Template:<name>&redirects=1 on "
                   + ", ".join(WIKIS)),
        "wikis": WIKIS,
        "user_agent": UA,
        "note": ("Ground truth for wikitext templates documented in .claude/skills. "
                 "A template exists when it resolves (directly or via redirect) on at "
                 "least one listed wiki; found_on records which. Regenerate with "
                 "scripts/refresh-template-snapshot.py; verify-wikitext-templates.py "
                 "checks the docs against this snapshot offline."),
        "templates": {n: results[n] for n in names},
    }
    OUT.write_text(json.dumps(snapshot, indent=1, sort_keys=True) + "\n")
    missing = [n for n in names if not results[n]["existing"]]
    print(f"Snapshot written to {OUT}", file=sys.stderr)
    print(f" {len(names)} names recorded, {len(missing)} not found on any wiki: {missing}",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
