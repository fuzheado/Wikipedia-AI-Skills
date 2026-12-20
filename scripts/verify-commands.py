#!/usr/bin/env python3
"""verify-commands.py — Check every CLI invocation in the skills against the
ground-truth command registry (scripts/command-registry.json).

Catches the "hallucinated command" bug class: `toolforge tools create`,
`toolforge env set`, `toolforge db list`, etc. — commands that look plausible
but do not exist in the real CLI. The registry is generated from live `--help`
output on the Toolforge bastion (scripts/refresh-command-registry.py), so this
also catches CLI drift whenever the registry is refreshed.

Usage:
    python3 scripts/verify-commands.py
    python3 scripts/verify-commands.py --json          # machine-readable output
    python3 scripts/verify-commands.py --max-age-days 0   # disable staleness warning
    python3 scripts/verify-commands.py --skills-dir .claude/skills

Exit codes: 0 = clean, 1 = violations found.

Scope: verifies invocations of binaries listed in the registry (mw, toolforge,
webservice, sql, become, pwb.py) — subcommands AND the `--flags` each binary
accepts (captured from its --help; `become` is a wrapper and is skipped).
Prose that *documents* removed commands is skipped when the surrounding line is
a removal/error context (e.g. "the `toolforge tools` family was removed",
"Error: No such command").

Invocation shapes covered (each was a blind spot that let a hallucinated
command slip through):
  * global flags before the subcommand — `toolforge --debug env set FOO`
    resolves `env` as the subcommand instead of skipping the whole line;
  * 4-space-indented code blocks — `    toolforge env set FOO` is an
    instruction context even without fences or backticks;
  * backslash-continued commands — `toolforge jobs run \\\n  --image x --nope`
    is checked as one logical command, with the reported line taken from the
    physical line that carries the offending token;
  * per-subcommand flags — when a registry entry provides `sub_flags`
    (captured by scripts/refresh-command-registry.py), flags after the
    subcommand are checked against that subcommand's own flag list instead of
    the binary-wide union.

Residual gap: binaries whose registry entry has `flags: null` (currently `mw`
and `pwb.py`, which are not introspected — see MANUAL_BINARIES in
refresh-command-registry.py) cannot be flag-checked. That is reported as a
loud warning on every run rather than silently passing; add a manual flag list
to the registry to close it.
"""

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_REGISTRY = SCRIPT_DIR / "command-registry.json"
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"

# Binaries the verifier knows about; invocations of anything else are ignored.
# Extend here + in the registry when new tooling is documented.
# `mw` is the official Wikimedia CLI; its registry entry is curated from the
# published manual rather than introspected (see MANUAL_BINARIES in
# refresh-command-registry.py), so a documented `mw <verb>` is still checked.
BINARIES = ("mw", "toolforge", "webservice", "sql", "become", "pwb.py")

# Binaries that exec an arbitrary command: their "flags" belong to the inner
# command, so flag checking is deliberately not applicable (not a gap).
WRAPPER_BINARIES = {"become"}

BIN_WORD_RE = re.compile(r"(?<![\w.-])(" + "|".join(re.escape(b) for b in BINARIES) + r")(?=\s)")
FLAG_RE = re.compile(r"--[a-z][a-z0-9-]+")
SEGMENT_SPLIT = re.compile(r"\|\||&&|[|;]")
QUOTED_RE = re.compile(r"'[^']*'|\"[^\"]*\"")
SUBCMD_TOKEN_RE = re.compile(r"[a-z][a-z-]*")
SUB_TOKEN_RE = re.compile(r"[a-z][a-z0-9_-]*")
INDENTED_CODE_RE = re.compile(r"^(?: {4}|\t)(\S.*)$")
LIST_MARKER_RE = re.compile(r"^(?:[-*+]\s|\d+[.)]\s|>|\|)")

# Lines in these contexts document *removals/failures*, not instructions.
REMOVAL_CONTEXT = re.compile(
    r"\b(removed|removal|no longer|does not exist|doesn't exist|"
    r"no CLI equivalent|no cli path|not available)\b",
    re.I,
)
ERROR_CONTEXT = re.compile(
    r"\b(Error:|No such command|command not found|unknown command|not found)\b",
    re.I,
)


def load_registry(path: Path) -> dict:
    return json.loads(path.read_text())


def registry_age_days(registry: dict) -> int | None:
    try:
        ts = datetime.strptime(registry["generated_at"], "%Y-%m-%dT%H:%M:%SZ")
    except (KeyError, ValueError):
        return None
    return (datetime.now(timezone.utc) - ts.replace(tzinfo=timezone.utc)).days


def unchecked_flag_binaries(registry: dict) -> list[str]:
    """Binaries in scope whose registry `flags` list is missing/null.

    Their flags cannot be verified offline; the caller must warn loudly instead
    of letting the gap pass as "clean". `become` is excluded because it is a
    wrapper whose flags belong to the inner command.
    """
    unchecked = []
    for name, cfg in sorted((registry.get("binaries") or {}).items()):
        if name not in BINARIES or name in WRAPPER_BINARIES:
            continue
        if not (cfg.get("flags") or cfg.get("sub_flags")):
            unchecked.append(name)
    return unchecked


def logical_lines(lines: list[str]) -> list[dict]:
    """Join backslash-continued physical lines into logical commands.

    Returns [{text, offsets, first, last}] where `offsets` is a sorted list of
    (char_offset, 1-based_lineno) for the start of each physical line inside
    the joined text, so a match offset can be reported on its true line.
    """
    out = []
    i, n = 0, len(lines)
    while i < n:
        first = i + 1
        parts: list[str] = []
        offsets: list[tuple[int, int]] = []
        while True:
            cur = lines[i]
            cont = cur.rstrip().endswith("\\")
            piece = cur.rstrip()[:-1] if cont else cur
            offsets.append((sum(len(p) for p in parts), i + 1))
            parts.append(piece)
            if cont and i + 1 < n:
                parts.append(" ")
                i += 1
                continue
            break
        out.append({
            "text": "".join(parts),
            "offsets": offsets,
            "first": first,
            "last": i + 1,
        })
        i += 1
    return out


def lineno_at(offsets: list[tuple[int, int]], offset: int) -> int:
    line = offsets[0][1]
    for off, ln in offsets:
        if off <= offset:
            line = ln
        else:
            break
    return line


def _fence_states(lines: list[str]) -> list[bool]:
    """Per physical line: True when the line is inside (or is) a fence."""
    state = [False] * len(lines)
    in_fence = False
    for i, line in enumerate(lines):
        if line.strip().startswith("```"):
            state[i] = True
            in_fence = not in_fence
            continue
        state[i] = in_fence
    return state


def _indented_code_states(lines: list[str], fence: list[bool]) -> list[bool]:
    """Per physical line: True when it starts a 4-space/tab indented code line.

    CommonMark indented code needs a blank line (or document start, or a
    preceding indented-code line) before it; indented list continuations are
    not code. Only the code lines themselves are marked.
    """
    state = [False] * len(lines)
    prev_blank = True
    in_block = False
    for i, line in enumerate(lines):
        if fence[i]:
            state[i] = False
            prev_blank = False
            in_block = False
            continue
        if not line.strip():
            prev_blank = True
            continue
        m = INDENTED_CODE_RE.match(line)
        if m and not LIST_MARKER_RE.match(m.group(1)) and (prev_blank or in_block):
            state[i] = True
            in_block = True
        else:
            in_block = False
        prev_blank = False
    return state


def scan_file(path: Path, registry: dict, stats: Counter | None = None) -> list[dict]:
    """Return violations: [{file, line, command, reason}].

    `stats`, when given, accumulates counts of flag tokens skipped because the
    binary has no registry flag list (reported as a warning by main()).
    """
    violations = []
    lines = path.read_text().splitlines()
    n = len(lines)

    # ctx_skip[i]: line i documents a removal/failure rather than instructing.
    # A +-1-line window around any marker line covers wrapped prose ("the
    # `toolforge tools...` family was\nremoved from the CLI"), and whole
    # blockquote blocks are marked when any line inside carries a marker
    # (e.g. the "Removed in CLI 0.3.x" table in toolforge-cli.md).
    marker = lambda s: bool(REMOVAL_CONTEXT.search(s) or ERROR_CONTEXT.search(s))
    ctx_skip = [False] * n
    for i, line in enumerate(lines):
        if marker(line):
            for j in (i - 1, i, i + 1):
                if 0 <= j < n:
                    ctx_skip[j] = True
    i = 0
    while i < n:
        if lines[i].lstrip().startswith(">"):
            j = i
            while j < n and lines[j].lstrip().startswith(">"):
                j += 1
            if any(marker(l) for l in lines[i:j]):
                for k in range(i, j):
                    ctx_skip[k] = True
            i = j
        else:
            i += 1

    fence = _fence_states(lines)
    indented = _indented_code_states(lines, fence)

    for block in logical_lines(lines):
        first, last = block["first"], block["last"]
        text, offsets = block["text"], block["offsets"]
        # A fence delimiter inside the joined span means the span crosses a
        # code-block boundary — skip the delimiter line itself.
        if any(lines[k - 1].strip().startswith("```") for k in range(first, last + 1)):
            continue
        if any(ctx_skip[k - 1] for k in range(first, last + 1)):
            continue

        in_fence = fence[first - 1]
        is_indented = indented[first - 1]

        line_fn = (lambda off, _o=offsets: lineno_at(_o, off))

        if in_fence or is_indented:
            # Whole line is instruction context (fenced or indented code).
            # Inline code spans inside it are just backticks around a command,
            # so checking the whole logical line covers them once.
            check_invocation(text, path, first, violations, registry,
                             line_fn=line_fn, stats=stats)
        else:
            # Inline code spans only (outside code blocks).
            for m in re.finditer(r"`([^`]+)`", text):
                base = m.start(1)
                check_invocation(
                    m.group(1), path, first, violations, registry,
                    line_fn=(lambda off, _b=base: lineno_at(offsets, _b + off)),
                    stats=stats,
                )

    return violations


def _resolve_subcommand(tokens: list[str], subs) -> tuple[str | None, int | None]:
    """Find the subcommand token, skipping global flags before it.

    `toolforge --debug env set FOO`: `--debug` is skipped, `env` is the
    subcommand candidate (and fails registry validation). If a later token is
    a known subcommand (a leading flag that takes a value, e.g.
    `toolforge --kubeconfig=file jobs list`), that one is preferred.
    """
    if not tokens:
        return None, None
    if not tokens[0].startswith("-"):
        return (tokens[0], 0) if SUB_TOKEN_RE.fullmatch(tokens[0]) else (None, None)
    for idx, tok in enumerate(tokens):
        if tok in subs:
            return tok, idx
    for idx, tok in enumerate(tokens):
        if not tok.startswith("-"):
            # first non-flag token after leading flags is the subcommand slot
            # (`toolforge --debug env set` → `env`); placeholders and prose
            # tails like `(toolforge)` do not look like a subcommand at all.
            return (tok, idx) if SUB_TOKEN_RE.fullmatch(tok) else (None, None)
    return None, None


def check_invocation(text: str, path: Path, lineno: int,
                     violations: list, registry: dict,
                     line_fn=None, stats: Counter | None = None) -> None:
    binaries = registry["binaries"]
    lfn = line_fn or (lambda _off: lineno)
    for m in BIN_WORD_RE.finditer(text):
        binary = m.group(1)
        prefix = text[:m.start()]
        if binary == "toolforge" and re.search(r"(?<![\w.-])mw\s+$", prefix):
            continue          # `mw toolforge …` — toolforge is an mw subcommand here
        if binary in WRAPPER_BINARIES:
            continue          # wrapper: subcommand belongs to the wrapped command

        ln = lfn(m.start())
        # Only the rest of the same shell segment belongs to this invocation.
        rest = SEGMENT_SPLIT.split(text[m.end():])[0]
        seg = QUOTED_RE.sub(lambda mm: " " * len(mm.group(0)), rest)
        tokens = [(tm.group(0), tm.start()) for tm in re.finditer(r"\S+", seg)]
        if not tokens:
            continue

        bin_cfg = binaries.get(binary)
        if bin_cfg is None:
            violations.append({"file": str(path), "line": ln,
                               "command": binary,
                               "reason": "unknown binary (not in registry)"})
            continue
        if not bin_cfg.get("subcommands"):
            continue  # positional-args binary (webservice/sql/become)

        subs = bin_cfg["subcommands"]
        t1, t1_idx = _resolve_subcommand([t for t, _ in tokens], set(subs))
        if t1 is None or t1_idx is None:
            continue          # flags only (e.g. `toolforge --version`) or prose

        # second token (sub-subcommand), if any — skip flags between
        t2 = None
        for tok, _off in tokens[t1_idx + 1:]:
            if tok.startswith("-"):
                continue
            if SUBCMD_TOKEN_RE.fullmatch(tok):
                t2 = tok
            break

        cmd = f"{binary} {t1}" + (f" {t2}" if t2 else "")

        if t1 not in subs:
            violations.append({"file": str(path),
                               "line": lfn(m.end() + tokens[t1_idx][1]),
                               "command": cmd,
                               "reason": f"unknown subcommand of {binary} "
                                         f"(registry: {', '.join(subs)})"})
            continue

        sub_kids = bin_cfg.get("sub", {}).get(t1, [])
        if t2 and sub_kids and t2 not in sub_kids:
            violations.append({"file": str(path),
                               "line": lfn(m.end() + tokens[t1_idx][1]),
                               "command": cmd,
                               "reason": f"unknown sub-subcommand of {binary} {t1} "
                                         f"(registry: {', '.join(sub_kids)})"})

    check_flags(text, path, lineno, violations, registry, line_fn=line_fn, stats=stats)


def check_flags(text: str, path: Path, lineno: int,
                violations: list, registry: dict,
                line_fn=None, stats: Counter | None = None) -> None:
    """Every --flag used in a known binary's invocation must exist in the registry."""
    binaries = registry["binaries"]
    lfn = line_fn or (lambda _off: lineno)
    unchecked = set(unchecked_flag_binaries(registry))
    for m in BIN_WORD_RE.finditer(text):
        binary = m.group(1)
        if binary in WRAPPER_BINARIES:
            continue          # wrapper: flags after it belong to the inner command
        prefix = text[:m.start()]
        if binary == "toolforge" and re.search(r"(?<![\w.-])mw\s+$", prefix):
            continue          # `mw toolforge shell` is an mw subcommand
        bin_cfg = binaries.get(binary) or {}
        known = set(bin_cfg.get("flags") or [])
        sub_flags = bin_cfg.get("sub_flags") or {}
        if not known and not sub_flags:
            if binary in unchecked:
                # Registry has no flag list for this binary (flags: null):
                # count the skipped tokens so main() can warn about them.
                seg = SEGMENT_SPLIT.split(text[m.end():])[0]
                seg = QUOTED_RE.sub(lambda mm: " " * len(mm.group(0)), seg)
                n = len(FLAG_RE.findall(seg))
                if n and stats is not None:
                    stats[f"unchecked:{binary}"] += n
            continue
        seg = SEGMENT_SPLIT.split(text[m.end():])[0]
        seg_start = m.end()
        # Keep offsets stable: replace quoted args with equal-length spaces.
        seg = QUOTED_RE.sub(lambda mm: " " * len(mm.group(0)), seg)

        # Subcommand position, for per-subcommand flag checks.
        tokens = [(tm.group(0), tm.start()) for tm in re.finditer(r"\S+", seg)]
        sub_name, sub_tok_idx = _resolve_subcommand([t for t, _ in tokens],
                                                    bin_cfg.get("subcommands") or {})
        sub_offset = tokens[sub_tok_idx][1] if sub_tok_idx is not None else None
        if binary == "toolforge" and sub_name == "webservice":
            # `toolforge webservice …` passes straight through to webservice
            known |= set((binaries.get("webservice") or {}).get("flags") or [])

        for fl_m in FLAG_RE.finditer(seg):
            fl = fl_m.group(0)
            allowed = known
            if sub_flags and sub_name and sub_name in sub_flags and sub_offset is not None \
                    and fl_m.start() > sub_offset:
                allowed = known | set(sub_flags[sub_name])
            if fl not in allowed:
                violations.append({"file": str(path), "line": lfn(seg_start + fl_m.start()),
                                   "command": f"{binary} {fl}",
                                   "reason": f"unknown flag of {binary} "
                                             f"(not in command-registry)"})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--max-age-days", type=int, default=120,
                    help="warn when registry is older than N days (0 = disable)")
    args = ap.parse_args(argv)

    if not args.skills_dir.is_dir():
        print(f"error: no such skills directory: {args.skills_dir}", file=sys.stderr)
        return 1

    registry = load_registry(args.registry)
    age = registry_age_days(registry)
    if args.max_age_days and age is not None and age > args.max_age_days:
        print(f"WARNING: command registry is {age} days old — run "
              f"scripts/refresh-command-registry.py to re-verify the CLI "
              f"surface (last: {registry['generated_at']})", file=sys.stderr)

    unchecked = unchecked_flag_binaries(registry)
    if unchecked:
        print(f"WARNING: flag coverage missing for {', '.join(unchecked)} — "
              f"their registry entry has `flags: null`, so `--flags` in the "
              f"skills are NOT verified for these binaries", file=sys.stderr)

    all_violations = []
    stats: Counter = Counter()
    md_files = sorted(args.skills_dir.rglob("*.md"))
    for md in md_files:
        all_violations.extend(scan_file(md, registry, stats=stats))

    skipped = {k.split(":", 1)[1]: v for k, v in sorted(stats.items())
               if k.startswith("unchecked:")}
    if skipped:
        total = sum(skipped.values())
        detail = ", ".join(f"{b}: {c}" for b, c in skipped.items())
        print(f"WARNING: {total} flag token(s) skipped on unchecked binaries ({detail})",
              file=sys.stderr)

    if args.json:
        print(json.dumps(all_violations, indent=2))
    else:
        for v in all_violations:
            print(f"  x {v['file']}:{v['line']}  {v['command']}  ({v['reason']})")
        warnings = len(unchecked) + (1 if skipped else 0)
        print(f"\n{len(md_files)} skill files scanned, {len(all_violations)} violation(s) found, "
              f"{warnings} warning(s).")

    return 1 if all_violations else 0


if __name__ == "__main__":
    sys.exit(main())
