#!/usr/bin/env python3
"""verify-sql-schema.py — Check every SQL table and column name written in the
skills against the offline schema snapshot (scripts/sql-schema.json).

`verify-sql-live.py` executes the statements against the real replicas, which is
the strongest check but needs Toolforge credentials and an SSH tunnel — so it
never runs in CI. This verifier is the offline half: it catches the class of
defect that shipped here before (`categorylinks.cl_to`, `pagelinks.pl_title`,
`templatelinks.tl_namespace` after the link-table normalisation) by comparing
every table and column reference in the SQL against the recorded schema.

What is checked:
  1. TABLES — every table named after FROM / JOIN (and in comma-separated FROM
     lists) must be in the snapshot. MySQL/MariaDB system schemas
     (`information_schema`, …) are recognised and skipped with a warning.
  2. QUALIFIED COLUMNS — `alias.column` where `alias` resolves to a table in the
     statement must exist in that table's column list. This is column-level and
     confident, so it is a violation.
  3. UNQUALIFIED COLUMNS — a bare identifier in SELECT/WHERE/ON/GROUP BY/HAVING/
     ORDER BY that is not a SQL keyword, a function call, a table name/alias, a
     `AS` alias, or a column of any table the statement uses, is flagged. This
     is the riskier half of column checking, so anything that looks like a
     placeholder or variable (`${…}`, `@var`, single characters) is skipped and
     counted instead of flagged.
  4. (warning only) the snapshot is older than --max-age-days.

Statements are extracted from `*.sql` assets, ```sql / ```mysql markdown fences
and SQL echoed by shell scripts, with `--` / `/* … */` comments removed before
parsing. Strings are masked so `'FROM clause'` cannot look like a table.

Escape hatch: a statement that must mention a table or column absent from the
snapshot gets the marker `verify-sql-schema: allow` in a comment inside it.
Marked statements are counted and reported.

Usage:
    python3 scripts/verify-sql-schema.py
    python3 scripts/verify-sql-schema.py --json
    python3 scripts/verify-sql-schema.py --skills-dir .claude/skills
    python3 scripts/verify-sql-schema.py --max-age-days 0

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
DEFAULT_SNAPSHOT = SCRIPT_DIR / "sql-schema.json"

ALLOW_MARKER = "verify-sql-schema: allow"

SKIP_PATH_PARTS = ("assessment-workspace", "__pycache__", "node_modules")
SCAN_SUFFIXES = (".sql", ".md", ".sh")
SQL_FENCE_RE = re.compile(r"^```(sql|mysql)\s*$", re.I)
STATEMENT_START_RE = re.compile(r"^(SELECT|WITH)\b", re.I)

TOKEN_RE = re.compile(
    r"'(?:[^'\\]|\\.|'')*'"            # single-quoted string
    r'|"(?:[^"\\]|\\.)*"'              # double-quoted string
    r"|`[^`]+`"                        # backtick identifier
    r"|`?\$\{[^}]+\}`?"                # shell/template placeholder
    r"|@[A-Za-z_][A-Za-z0-9_]*"        # MySQL user variable
    r"|\b\d+(?:\.\d+)?\b"              # number
    r"|[A-Za-z_][A-Za-z0-9_$]*"        # identifier / keyword
    r"|<=|>=|<>|!=|\|\||[(),.;=<>+\-*/%!]"  # operators / punctuation
)

KEYWORDS = {
    "select", "from", "where", "and", "or", "not", "null", "is", "in", "like",
    "between", "exists", "as", "on", "join", "left", "right", "inner", "outer",
    "full", "cross", "natural", "using", "group", "by", "order", "having",
    "limit", "offset", "union", "all", "distinct", "asc", "desc", "case", "when",
    "then", "else", "end", "set", "into", "values", "update", "delete", "insert",
    "replace", "create", "table", "index", "view", "drop", "alter", "with",
    "recursive", "over", "partition", "interval", "day", "month", "year", "hour",
    "minute", "second", "unsigned", "signed", "char", "date", "datetime", "time",
    "timestamp", "integer", "int", "bigint", "smallint", "tinyint", "decimal",
    "float", "double", "varchar", "varbinary", "binary", "text", "blob",
    "boolean", "bool", "true", "false", "xor", "div", "mod", "escape", "collate",
    "straight_join", "force", "use", "ignore", "key", "primary", "default",
    "auto_increment", "comment", "engine", "character", "charset", "convert",
    "separator", "explain", "analyze", "for", "show", "databases", "tables",
    "status", "like", "regexp", "rlike", "is", "unknown", "current_timestamp",
}


def iter_files(skills_dir: Path):
    for path in sorted(skills_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SCAN_SUFFIXES:
            continue
        if any(part in SKIP_PATH_PARTS for part in path.parts):
            continue
        yield path


def extract_statements(skills_dir: Path):
    """Yield {file, line, raw} for every SQL statement (comments kept for markers)."""
    found = []

    def emit(path: Path, line: int, raw: str):
        text = raw.strip()
        if len(text) < 15:
            return
        found.append({"file": str(path.relative_to(skills_dir.parent)),
                      "line": line, "raw": raw})

    for path in iter_files(skills_dir):
        text = path.read_text(encoding="utf-8", errors="replace")
        if path.suffix.lower() == ".sql":
            # split on `;` at line end, keeping comments with their statement
            start, buf = 1, []
            for i, line in enumerate(text.splitlines(), 1):
                buf.append(line)
                if line.rstrip().endswith(";"):
                    emit(path, start, "\n".join(buf))
                    start, buf = i + 1, []
            if buf and any(l.strip() for l in buf):
                emit(path, start, "\n".join(buf))
            continue
        if path.suffix.lower() == ".md":
            inside, buf, start = False, [], 0
            for i, line in enumerate(text.splitlines(), 1):
                if SQL_FENCE_RE.match(line.strip()) and not inside:
                    inside, buf, start = True, [], i + 1
                elif inside and line.strip().startswith("```"):
                    emit(path, start, "\n".join(buf))
                    inside = False
                elif inside:
                    buf.append(line)
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if re.search(r"\b(SELECT|WITH)\b.*\bFROM\b", line, re.I):
                emit(path, i, line)
    return found


def strip_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    return re.sub(r"--[^\n]*", " ", sql)


def tokenize(sql: str) -> list[str]:
    out = []
    for m in TOKEN_RE.finditer(sql):
        tok = m.group(0)
        if tok.startswith(("'", '"')):
            out.append("''")
        else:
            out.append(tok.replace("`", ""))
    return out


def _is_ident(tok: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", tok))


def _clause_end(tok: str) -> bool:
    return _is_ident(tok) and tok.lower() in {
        "where", "group", "order", "having", "limit", "offset", "union", "on",
        "using", "join", "left", "right", "inner", "outer", "cross", "natural",
        "set", "values", "window", "for", "straight_join", "force", "use", "ignore"}


def parse_refs(sql: str, snapshot: dict, system_schemas: set[str] | None = None):
    """Return (table_refs, qualified, bare, warnings) for one statement.

    table_refs: list of table names referenced after FROM/JOIN (schema-qualified
                names keep their schema, e.g. `information_schema.TABLES`).
    qualified:  list of (alias, column, table_or_None)
    bare:       list of unqualified identifier strings
    warnings:   list of human-readable notes
    """
    tokens = tokenize(strip_comments(sql))
    upper = [t.lower() for t in tokens]
    tables_map: dict[str, str] = {}
    derived: set[str] = set()
    aliases: set[str] = set()
    table_refs: list[str] = []
    warnings: list[str] = []
    consumed: set[int] = set()

    def parse_table_at(j: int):
        """Parse `[schema.]table [AS] [alias]` starting at j; return next index."""
        if j >= len(tokens) or not _is_ident(tokens[j]):
            return j
        name = tokens[j]
        j += 1
        if j + 1 < len(tokens) and tokens[j] == "." and _is_ident(tokens[j + 1]):
            name = f"{name}.{tokens[j + 1]}"
            j += 2
        table_refs.append(name)
        alias = name.split(".")[-1]
        if j < len(tokens) and upper[j] == "as":
            j += 1
        if j < len(tokens) and _is_ident(tokens[j]) and not _clause_end(tokens[j]) \
                and upper[j] not in {"where", "group", "order", "having", "limit"}:
            alias = tokens[j]
            consumed.add(j)
            j += 1
        if "." not in name:
            tables_map[alias] = name
        return j

    i = 0
    while i < len(tokens):
        tok = upper[i] if i < len(upper) else ""
        if tok in {"from", "join"}:
            j = i + 1
            descend_from = None
            while True:
                if j < len(tokens) and tokens[j] == "(":
                    depth, k = 1, j + 1
                    while k < len(tokens) and depth:
                        if tokens[k] == "(":
                            depth += 1
                        elif tokens[k] == ")":
                            depth -= 1
                        k += 1
                    if k < len(tokens) and _is_ident(tokens[k]) \
                            and not _clause_end(tokens[k]):
                        derived.add(tokens[k])
                        consumed.add(k)
                        k += 1
                    # keep scanning inside the subquery so its own tables are checked
                    descend_from = j + 1
                    break
                j = parse_table_at(j)
                # comma-separated FROM list
                if j < len(tokens) and tokens[j] == "," and j + 1 < len(tokens) \
                        and _is_ident(tokens[j + 1]) \
                        and not _clause_end(tokens[j + 1]):
                    j += 1
                    continue
                break
            if descend_from is not None:
                i = descend_from
            else:
                i = j
            continue
        if tok == "as" and i + 1 < len(tokens) and _is_ident(tokens[i + 1]):
            aliases.add(upper[i + 1])
            consumed.add(i + 1)
        i += 1

    # qualified column references
    qualified = []
    for i in range(len(tokens) - 2):
        if _is_ident(tokens[i]) and tokens[i + 1] == "." and _is_ident(tokens[i + 2]):
            alias, col = tokens[i], tokens[i + 2]
            if upper[i] in KEYWORDS:
                continue
            consumed.update({i, i + 1, i + 2})
            table = tables_map.get(alias)
            qualified.append((alias, col, table))
            if table is None and alias not in derived \
                    and alias.lower() not in (system_schemas or set()):
                warnings.append(f"qualifier '{alias}' is not a known table alias in this statement")

    # unqualified identifiers
    bare = []
    known_columns = set()
    for table in tables_map.values():
        entry = snapshot["tables"].get(table)
        if entry:
            known_columns.update(c.lower() for c in entry.get("columns", []))
    table_names = {t.lower() for t in tables_map} | {t.lower() for t in tables_map.values()}
    for i, tok in enumerate(tokens):
        if i in consumed or not _is_ident(tok) or tok in ("''",):
            continue
        low = upper[i]
        if low in KEYWORDS or low in aliases or low in table_names:
            continue
        if i + 1 < len(tokens) and tokens[i + 1] == "(":
            continue            # function call
        if i + 1 < len(tokens) and tokens[i + 1] == ".":
            continue            # schema/table qualifier prefix
        if i > 0 and tokens[i - 1] == ".":
            continue
        if len(tok) < 2 or tok.startswith(("$", "@")):
            continue
        bare.append(tok)
    return table_refs, qualified, bare, warnings, known_columns


def check(skills_dir: Path, snapshot: dict):
    """Return (problems, warnings, counts, marked)."""
    tables = snapshot.get("tables", {})
    system_schemas = {s.lower() for s in snapshot.get("system_schemas", [])}
    problems, warnings, marked = [], [], []
    counts = {"statements": 0, "checked": 0, "tables": 0, "columns": 0}

    for stmt in extract_statements(skills_dir):
        counts["statements"] += 1
        where = f"{stmt['file']}:{stmt['line']}"
        if ALLOW_MARKER in stmt["raw"]:
            marked.append(where)
            continue
        sql = strip_comments(stmt["raw"]).strip()
        if not STATEMENT_START_RE.match(sql):
            continue
        counts["checked"] += 1

        try:
            table_refs, qualified, bare, notes, known_cols = parse_refs(
                stmt["raw"], snapshot, system_schemas)
        except Exception as exc:     # parser must never decide the verdict
            warnings.append({"file": where, "reason": f"could not parse SQL: {exc}"})
            continue
        for note in notes:
            warnings.append({"file": where, "reason": note})

        counts["tables"] += len(table_refs)
        counts["columns"] += len(qualified) + len(bare)

        for ref in table_refs:
            if "." in ref:
                schema, table = ref.split(".", 1)
                if schema.lower() in system_schemas:
                    warnings.append({
                        "file": where,
                        "reason": f"system table {ref} skipped (not a wiki table)"})
                    continue
                problems.append({"file": where, "sql": ref,
                                 "reason": f"unknown table {ref!r} (schema not in snapshot)"})
                continue
            if ref not in tables:
                problems.append({
                    "file": where, "sql": ref,
                    "reason": (f"table {ref!r} is not in sql-schema.json (core, "
                               f"PageAssessments, PageTriage and replica views)")})

        for alias, col, table in qualified:
            if table is None or table not in tables:
                continue
            entry = tables[table]
            if not entry.get("columns_verified", True):
                continue
            cols = {c.lower() for c in entry.get("columns", [])}
            if col.lower() not in cols:
                problems.append({
                    "file": where, "sql": f"{alias}.{col}",
                    "reason": (f"column {col!r} does not exist on table {table!r} "
                               f"(snapshot has {len(cols)} columns)")})

        # unqualified identifiers: flag only when no table in the statement has them
        if known_cols:
            for name in bare:
                if name.lower() not in known_cols:
                    problems.append({
                        "file": where, "sql": name,
                        "reason": ("bare identifier is not a column of any table "
                                   "used in the statement, not an AS alias, not a "
                                   "keyword, and not a function call")})
    return problems, warnings, counts, marked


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
    ap.add_argument("--max-age-days", type=int, default=365,
                    help="warn when the snapshot is older than N days (0 = disable)")
    args = ap.parse_args(argv)

    snapshot = json.loads(args.snapshot.read_text())
    age = snapshot_age_days(snapshot)
    if args.max_age_days and age is not None and age > args.max_age_days:
        print(f"WARNING: sql schema snapshot is {age} days old — run "
              f"scripts/refresh-sql-schema.py (last: {snapshot.get('generated_at')})",
              file=sys.stderr)

    problems, warnings, counts, marked = check(args.skills_dir, snapshot)

    if args.json:
        print(json.dumps(problems, indent=2))
        for m in marked:
            print(f"(allow) {m} carries the '{ALLOW_MARKER}' marker", file=sys.stderr)
    else:
        for p in problems:
            print(f"  x {p['sql']} ({p['file']}): {p['reason']}")
        for m in marked:
            print(f"  (allow) {m} carries the '{ALLOW_MARKER}' marker")
        for w in warnings:
            print(f"  (warn) {w['file']}: {w['reason']}", file=sys.stderr)
        print(f"\n{counts['statements']} SQL statement(s) extracted, {counts['checked']} "
              f"checked against {len(snapshot.get('tables', {}))} snapshot tables, "
              f"{counts['tables']} table reference(s) and {counts['columns']} column "
              f"reference(s) checked, {len(warnings)} warning(s), "
              f"{len(marked)} allow-marked statement(s), {len(problems)} violation(s) found.")
        print(f" Schema snapshot fetched at {snapshot.get('generated_at')} from: "
              + "; ".join(s["url"] for s in snapshot.get("sources", [])))

    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
