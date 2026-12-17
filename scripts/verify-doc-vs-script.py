#!/usr/bin/env python3
"""verify-doc-vs-script.py — Check that what a skill's docs say a shipped script
accepts is what the script actually accepts.

Catches the "documented option that does not exist" bug class: SKILL.md shows
`./scripts/fetch-diff.sh --page "Albert Einstein" --stats` while fetch-diff.sh
prints `Unknown: --stats`, or a documented env var (`WIKIPEDIA_USER_AGENT`) that
no script in the skill ever reads. Docs drift from scripts because nobody runs
the examples, and both failures look like working commands to a reader.

Checks (offline, static — no script is executed):
  1. documented-but-fake flags (violation): a `--flag` on a command line that
     invokes one of the skill's scripts must be accepted by that script.
     Python scripts are parsed with `ast` (`add_argument(...)` calls, plus
     string literals compared against `sys.argv`); shell scripts by `case`
     labels and `[ "$1" = "--flag" ]` comparisons; a wrapper script that
     forwards `"$@"` to another script inherits that script's flags.
  2. documented env vars with no reader (violation): a variable listed in an
     env table, a `- \\`NAME\\`` bullet, or an "environment variable" sentence
     must be read by at least one script in the skill (`os.environ`/`os.getenv`
     for Python, `$VAR`/`${VAR:-…}` for shell).
  3. real-but-undocumented flags (warning, NOT a failure): flags a script
     accepts that no doc line mentions. Counted in the summary so the drift is
     visible without blocking docs that describe a useful subset.

Escape hatch: put the marker `doc-vs-script: allow` on a line (for a
backslash-continued command, anywhere in the logical command) that deliberately
documents a flag or variable the scripts do not read, e.g. an env var set by
the hosting platform rather than an input to the script. Marked lines are
counted and reported, so the escape hatch cannot hide silently.

Residual gap: helper modules under `assets/` are only checked when a script
delegates to them; their own documented flags are out of scope.

Usage:
    python3 scripts/verify-doc-vs-script.py
    python3 scripts/verify-doc-vs-script.py --json
    python3 scripts/verify-doc-vs-script.py --skills-dir .claude/skills
    python3 scripts/verify-doc-vs-script.py --show-warnings

Exit codes: 0 = clean, 1 = violations found.
"""

import argparse
import ast
import json
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / ".claude" / "skills"

ALLOW_MARKER = "doc-vs-script: allow"

SCRIPT_SUFFIXES = (".py", ".sh", ".bash")
FLAG_RE = re.compile(r"(?<![\w-])(--[a-z][a-z0-9-]+)")
SHELL_CASE_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s;(]))((?:--?[A-Za-z][\w-]*(?:=[^\s|)]*)?\|?)+)\)"
)
SHELL_CMP_RE = re.compile(r"""(?:==|!=|=)\s*["'](--?[a-z][a-z0-9-]*(?:=[^"']*)?)["']""")
SHELL_DELEGATE_RE = re.compile(r"([\w./${}-]+\.(?:py|sh)\b)")
PY_ENV_RES = (
    re.compile(r"""os\.environ\s*(?:\.get\s*\(|\[)\s*["']([A-Z][A-Z0-9_]+)["']"""),
    re.compile(r"""os\.getenv\s*\(\s*["']([A-Z][A-Z0-9_]+)["']"""),
    re.compile(r"""environ\.get\s*\(\s*["']([A-Z][A-Z0-9_]+)["']"""),
    re.compile(r"""(?<![\w.])getenv\s*\(\s*["']([A-Z][A-Z0-9_]+)["']"""),
)
SHELL_ENV_RES = (
    re.compile(r"\$\{([A-Z][A-Z0-9_]*)(?:[:?=+-][^}]*)?\}"),
    re.compile(r"\$([A-Z][A-Z0-9_]+)\b"),
)
UPPER_NAME = r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+"
# Documented env var contexts (non-fenced lines unless noted).
ENV_TABLE_ROW_RE = re.compile(r"^\s*\|\s*`?(" + UPPER_NAME + r")`?\s*\|")
ENV_BULLET_RE = re.compile(
    r"^\s*[-*]\s+\*{0,2}`?(" + UPPER_NAME + r")`?\*{0,2}\s*(?:[—:–-]|\()"
)
ENV_WORDING_RES = (
    re.compile(r"`?(" + UPPER_NAME + r")`?\s+(?:environment\s+variable|env\s+var)"),
    re.compile(r"(?:environment\s+variable|env\s+var)s?\s*[`'\"$]?(" + UPPER_NAME + r")"),
)


class Script:
    """One shipped script and the surface it actually accepts."""

    def __init__(self, path: Path, skill: str):
        self.path = path
        self.skill = skill
        self.name = path.name
        self.kind = "python" if path.suffix == ".py" else "shell"
        self.flags: set[str] | None = set()
        self.env: set[str] = set()
        self.documented: set[str] = set()
        self.parse_error: str | None = None


def python_surface(src: str) -> tuple[set[str] | None, set[str]]:
    """Flags accepted and env vars read by a Python script (AST + argv literals)."""
    env: set[str] = set()
    for rx in PY_ENV_RES:
        env.update(rx.findall(src))
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return None, env

    flags: set[str] = set()
    if re.search(r"^\s*(?:import\s+argparse|from\s+argparse\s+import)", src, re.M):
        flags |= {"--help", "-h"}          # argparse adds these implicitly
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = getattr(fn, "attr", None) or getattr(fn, "id", None)
        if name != "add_argument":
            continue
        for arg in node.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) \
                    and arg.value.startswith("-"):
                flags.add(arg.value)
    # Manual argv parsing: a `--flag` string literal compared against sys.argv.
    for line in src.splitlines():
        if "argv" in line or re.search(r"""(?:==|!=|=)\s*["']--""", line):
            flags.update(re.findall(r"""["'](--[a-z][a-z0-9-]+)["']""", line))
    return flags, env


def shell_surface(src: str) -> tuple[set[str], set[str]]:
    """Flags accepted and env vars read by a shell script."""
    env: set[str] = set()
    for rx in SHELL_ENV_RES:
        env.update(rx.findall(src))
    flags: set[str] = set()
    for line in src.splitlines():
        if line.lstrip().startswith("#"):
            continue
        for m in SHELL_CASE_RE.finditer(line):
            for tok in m.group(1).split("|"):
                tok = tok.split("=", 1)[0]
                if re.fullmatch(r"--?[A-Za-z][\w-]*", tok):
                    flags.add(tok)
        for m in SHELL_CMP_RE.finditer(line):
            flags.add(m.group(1).split("=", 1)[0])
    return flags, env


def _delegated_script(path: Path, by_name: dict[str, list[Path]]) -> list[Path]:
    """Scripts a wrapper forwards `"$@"` to (e.g. `01-diagnose.sh` → `.py`)."""
    src = path.read_text(errors="replace")
    if '"$@"' not in src:
        return []
    out = []
    for m in SHELL_DELEGATE_RE.finditer(src):
        for cand in by_name.get(Path(m.group(1)).name, []):
            if cand.resolve() != path.resolve():
                out.append(cand)
    return out


def collect_scripts(skills_dir: Path) -> tuple[dict[Path, Script], dict[str, list[Script]]]:
    """Parse every skill script once; return (by_path, per-skill scripts list)."""
    all_paths: list[tuple[Path, str]] = []
    skill_files: dict[str, dict[str, list[Path]]] = {}
    per_skill_paths: dict[str, list[Path]] = {}
    for skill in sorted(p for p in skills_dir.iterdir() if p.is_dir()):
        sdir = skill / "scripts"
        if not sdir.is_dir():
            continue
        scripts = sorted(p for p in sdir.rglob("*")
                         if p.is_file() and p.suffix in SCRIPT_SUFFIXES)
        if not scripts:
            continue
        per_skill_paths[skill.name] = scripts
        by_name: dict[str, list[Path]] = {}
        for f in skill.rglob("*"):
            if f.is_file() and f.suffix in SCRIPT_SUFFIXES:
                by_name.setdefault(f.name, []).append(f)
        skill_files[skill.name] = by_name
        for s in scripts:
            all_paths.append((s, skill.name))

    by_path: dict[Path, Script] = {}
    per_skill: dict[str, list[Script]] = {}
    for path, skill_name in all_paths:
        script = Script(path, skill_name)
        src = path.read_text(errors="replace")
        if script.kind == "python":
            script.flags, script.env = python_surface(src)
            if script.flags is None:
                script.parse_error = "could not be parsed as Python"
        else:
            script.flags, script.env = shell_surface(src)
        by_path[path.resolve()] = script
        per_skill.setdefault(skill_name, []).append(script)

    # Wrapper scripts inherit the flags of the scripts they forward `"$@"` to.
    for path, skill_name in all_paths:
        script = by_path[path.resolve()]
        if script.kind != "shell" or script.flags is None:
            continue
        seen = {path.resolve()}
        stack = [path]
        while stack:
            cur = stack.pop()
            for target in _delegated_script(cur, skill_files[skill_name]):
                res = target.resolve()
                if res in seen:
                    continue
                seen.add(res)
                target_script = by_path.get(res)
                if target_script is None:
                    src = target.read_text(errors="replace")
                    if target.suffix == ".py":
                        tflags, tenv = python_surface(src)
                    else:
                        tflags, tenv = shell_surface(src)
                else:
                    tflags, tenv = target_script.flags, target_script.env
                if tflags:
                    script.flags |= tflags
                script.env |= tenv
                stack.append(target)
    return by_path, per_skill


def logical_lines(lines: list[str]) -> list[dict]:
    """Join backslash-continued physical lines into logical commands."""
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
        out.append({"text": "".join(parts), "offsets": offsets,
                    "first": first, "last": i + 1})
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


def _script_mentions(text: str, skill_name: str, doc: Path, skills_dir: Path,
                     scripts: list[Script], by_path: dict[Path, Script]):
    """Find script references on a logical line → [(start, end, Script)]."""
    mentions: list[tuple[int, int, Script]] = []
    by_name = {s.name: s for s in scripts if s.skill == skill_name}
    for name, script in by_name.items():
        rx = re.compile(r"(?<![\w.-])" + re.escape(name) + r"(?![\w.-])")
        for m in rx.finditer(text):
            mentions.append((m.start(), m.end(), script))
    # Cross-skill references (`../pattypan/scripts/build_pattypan_spreadsheet.py`).
    skill_dir = skills_dir / skill_name
    for m in re.finditer(r"(?:\.\./[\w-]+/)+scripts/[\w./-]+\.(?:py|sh|bash)", text):
        rel = m.group(0)
        # resolve relative to the directory this doc belongs to
        target = (doc.parent / rel).resolve()
        if not target.exists():
            target = (skill_dir / rel).resolve()
        script = by_path.get(target)
        if script is not None:
            mentions.append((m.start(), m.end(), script))
    if not mentions:
        return []
    mentions.sort(key=lambda t: (t[0], -(t[1] - t[0])))
    # Drop mentions nested inside a longer one (path match vs bare basename).
    kept: list[tuple[int, int, Script]] = []
    for mention in mentions:
        if kept and mention[0] < kept[-1][1]:
            continue
        kept.append(mention)
    return kept


def scan_docs(skills_dir: Path, scripts: list[Script], by_path: dict[Path, Script],
              skill_name: str):
    """Return (violations, allow_marked) for one skill's docs."""
    skill_dir = skills_dir / skill_name
    docs = [skill_dir / "SKILL.md"]
    if (skill_dir / "references").is_dir():
        docs += sorted((skill_dir / "references").rglob("*.md"))
    violations: list[dict] = []
    allowed: list[dict] = []

    def rel(p: Path) -> str:
        try:
            return str(p.relative_to(skills_dir.parent))
        except ValueError:
            return str(p)

    scripts_env: set[str] = set()
    for s in scripts:
        if s.skill == skill_name:
            scripts_env |= s.env

    for doc in docs:
        if not doc.exists():
            continue
        lines = doc.read_text().splitlines()

        # ---- flags: script invocations (logical lines) --------------------
        for block in logical_lines(lines):
            text, offsets = block["text"], block["offsets"]
            mentions = _script_mentions(text, skill_name, doc, skills_dir,
                                        scripts, by_path)
            if not mentions:
                continue
            if ALLOW_MARKER in text:
                allowed.append({"file": rel(doc), "line": block["first"],
                                "reason": "flag/env documentation marked allow"})
                continue
            for idx, (start, end, script) in enumerate(mentions):
                region_end = mentions[idx + 1][0] if idx + 1 < len(mentions) else len(text)
                region = text[end:region_end]
                for fm in FLAG_RE.finditer(region):
                    flag = fm.group(1)
                    script.documented.add(flag)
                    if script.flags is None:
                        continue
                    if flag not in script.flags:
                        violations.append({
                            "file": rel(doc),
                            "line": lineno_at(offsets, end + fm.start()),
                            "script": script.name,
                            "flag": flag,
                            "reason": "documented flag is not accepted by the script",
                        })

        # ---- env vars: documented configuration ---------------------------
        in_fence = False
        for i, line in enumerate(lines):
            if line.strip().startswith("```"):
                in_fence = not in_fence
                continue
            if ALLOW_MARKER in line:
                # Counted once per logical line above if it carried a script
                # mention; otherwise record it here.
                if not any(a["file"] == rel(doc) and a["line"] == i + 1 for a in allowed):
                    allowed.append({"file": rel(doc), "line": i + 1,
                                    "reason": "documentation marked allow"})
                continue
            names: set[str] = set()
            if not in_fence:
                m = ENV_TABLE_ROW_RE.match(line)
                if m:
                    names.add(m.group(1))
                m = ENV_BULLET_RE.match(line)
                if m:
                    names.add(m.group(1))
                for rx in ENV_WORDING_RES:
                    names.update(rx.findall(line))
            for name in sorted(names):
                if name in scripts_env:
                    continue
                violations.append({
                    "file": rel(doc),
                    "line": i + 1,
                    "env": name,
                    "reason": "documented env var is read by no script in this skill",
                })

    return violations, allowed


def undocumented_flags(scripts: list[Script]) -> list[dict]:
    warnings = []
    for s in scripts:
        if s.flags is None:
            continue
        for flag in sorted(s.flags - s.documented - {"-h", "--help"}):
            warnings.append({"skill": s.skill, "script": s.name, "flag": flag})
    return warnings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR,
                    help="skills directory to scan (default: .claude/skills)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--show-warnings", action="store_true",
                    help="also list real-but-undocumented flags (warnings)")
    args = ap.parse_args(argv)

    if not args.skills_dir.is_dir():
        print(f"error: no such skills directory: {args.skills_dir}", file=sys.stderr)
        return 1

    by_path, per_skill = collect_scripts(args.skills_dir)
    all_scripts = [s for scripts in per_skill.values() for s in scripts]

    violations: list[dict] = []
    allowed: list[dict] = []
    documented_checks = 0
    for skill_name, scripts in sorted(per_skill.items()):
        v, a = scan_docs(args.skills_dir, scripts, by_path, skill_name)
        violations.extend(v)
        allowed.extend(a)
    for s in all_scripts:
        documented_checks += len(s.documented)
    warnings = undocumented_flags(all_scripts)
    real_flags = sum(len(s.flags or ()) for s in all_scripts)

    if args.json:
        print(json.dumps({
            "violations": violations,
            "warnings": warnings,
            "allow_marked": allowed,
            "stats": {
                "skills_with_scripts": len(per_skill),
                "scripts": len(all_scripts),
                "real_flags": real_flags,
                "documented_flag_checks": documented_checks,
                "violations": len(violations),
                "warnings": len(warnings),
                "allow_marked": len(allowed),
            },
        }, indent=2))
    else:
        for v in violations:
            where = f"{v['file']}:{v['line']}"
            if "flag" in v:
                subject = f"{v['script']} {v['flag']}"
            else:
                subject = v["env"]
            print(f"  x {where}  {subject}  ({v['reason']})")
        for a in allowed:
            print(f"  (allow) {a['file']}:{a['line']} carries the '{ALLOW_MARKER}' marker")
        if args.show_warnings:
            for w in warnings:
                print(f"  ! {w['script']} {w['flag']}  (accepted but undocumented)")
        print(
            f"\n{len(per_skill)} skills with scripts, {len(all_scripts)} scripts, "
            f"{real_flags} accepted flags ({documented_checks} documented checks), "
            f"{len(violations)} violation(s), {len(warnings)} undocumented-flag "
            f"warning(s), {len(allowed)} allow-marked line(s)."
        )

    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
