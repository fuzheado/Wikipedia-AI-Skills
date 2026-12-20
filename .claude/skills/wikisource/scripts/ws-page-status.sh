#!/usr/bin/env bash
# =============================================================================
# ws-page-status.sh — Show proofreading progress for a Wikisource work
#
# Queries the Wikisource API for proofreading statistics on a given Index:
# page, showing how many pages are at each quality level.
#
# Usage:
#   ./ws-page-status.sh <lang> <index_title>
#
# Examples:
#   ./ws-page-status.sh en "Index:Pride and Prejudice"
#   ./ws-page-status.sh fr "Index:Les Misérables"
#   ./ws-page-status.sh --help
# =============================================================================

set -euo pipefail

LANG="${1:-}"
INDEX="${2:-}"

if [ -z "$LANG" ] || [ "$LANG" = "--help" ] || [ -z "$INDEX" ]; then
    echo "Usage: $0 <lang> <index_title>"
    echo ""
    echo "Show proofreading progress for a Wikisource work."
    echo ""
    echo "Arguments:"
    echo "  lang          Language code (en, fr, de, etc.)"
    echo "  index_title   Title of the Index: page"
    echo ""
    echo "Examples:"
    echo "  $0 en \"Index:Pride and Prejudice\""
    echo "  $0 fr \"Index:Les Misérables\""
    exit 0
fi

API="https://${LANG}.wikisource.org/w/api.php"
UA="WsPageStatus/1.0 (https://example.com; user@example.com)"

echo "╔══════════════════════════════════════════════════════════════╗"
echo "║  Wikisource Proofreading Status                              ║"
echo "║  Work: $INDEX"
echo "║  Wiki: ${LANG}.wikisource.org"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""

# Fetch proofread status via the API: resolve the Page namespace
# (meta=proofreadinfo), then enumerate the Index's Page: pages with
# generator=allpages + prop=proofread (there is no list=proofreadpages).
echo "Fetching proofreading data..."
RESULT=$(python3 - "$API" "$UA" "$INDEX" <<'PY'
import json
import sys
import urllib.parse
import urllib.request

api, ua, index_title = sys.argv[1], sys.argv[2], sys.argv[3]


def get(params):
    params = dict(params, action="query", format="json")
    url = api + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())


ns = get({"meta": "proofreadinfo", "prpiprop": "namespaces"})
page_ns = (ns.get("query", {})
             .get("proofreadnamespaces", {})
             .get("page", {})
             .get("id", 104))

title = index_title.strip()
if title.lower().startswith("index:"):
    title = title.split(":", 1)[1]
prefix = title.replace(" ", "_") + "/"

quality = {0: 0, 1: 0, 2: 0, 3: 0, 4: 0}
quality_labels = {0: "Without text", 1: "Not proofread", 2: "Problematic",
                  3: "Proofread", 4: "Validated"}

cont = {}
while True:
    data = get(dict({
        "generator": "allpages",
        "gapnamespace": str(page_ns),
        "gapprefix": prefix,
        "gaplimit": "max",
        "prop": "proofread",
    }, **cont))
    for pdata in data.get("query", {}).get("pages", {}).values():
        q = int(pdata.get("proofread", {}).get("quality", 0))
        quality[q] = quality.get(q, 0) + 1
    nxt = data.get("continue") or {}
    if not nxt.get("gapcontinue"):
        break
    cont = {k: v for k, v in nxt.items() if k in ("gapcontinue", "continue")}

total = sum(quality.values())

if total == 0:
    print("ERROR: No pages found. The Index may not exist or have no pages.")
    sys.exit(0)

done = quality[3] + quality[4]
pct = round(done / total * 100)

print(f"Total pages: {total}")
print()
for level in [4, 3, 2, 1, 0]:
    count = quality[level]
    bar_len = round(count / total * 40) if total > 0 else 0
    bar = "█" * bar_len + "░" * (40 - bar_len)
    print(f"  {quality_labels[level]:15s} {count:4d}  {bar} {count/total*100:5.1f}%")
print()
print(f"Completed: {done}/{total} ({pct}%)")
print(f"Remaining: {total - done}")
PY
)

if [[ "$RESULT" == ERROR:* ]]; then
    echo "❌ $RESULT"
    exit 1
fi

echo "$RESULT"
echo ""

# Show page-by-page breakdown (compact)
echo "────────────────────────────────────────────"
echo "Would you like to see a page-by-page breakdown?"
echo "Pass --verbose to the script for full details."
echo "────────────────────────────────────────────"
echo ""
echo "Tip: To list pages at a specific quality level, use:"
echo "  https://${LANG}.wikisource.org/w/index.php?title=Special:PagesWithProofreadErrors&quality=0"
echo ""
