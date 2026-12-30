"""check_no_leak: make sure no code or distinctive names from a PRIVATE repo appear in this PUBLIC skill.

Usage
    python check_no_leak.py --private <path-to-private-repo> [--public <skill dir or repo>] [--history] [--allow name1,name2]

What it checks (only files tracked by git in the private repo are read, so untracked secrets such as `.env`
are never opened):
  1. LINES       any non-trivial line (>= 30 chars, >= 3 words, whitespace-normalised) from a private tracked
                 text file that also appears in a public file.
  2. IDENTIFIERS function/class/constant names (>= 10 chars, snake_case/camelCase/UPPER_SNAKE) defined in the
                 private Python/JS/Go sources, `/api/...` route strings, and env-var names from *.env.example,
                 that appear as whole words in public files. Generic names that collide by accident can be
                 passed with --allow after you review them.
  3. HISTORY     with --history, the same checks on every line ever ADDED in the public repo's git history
                 (a file deleted in a later commit is still public). Use --rev HEAD to scan only the current
                 branch; the default scans every ref.

Exit code 0 = clean, 1 = findings. It prints PUBLIC locations and the matched token or line, never private
file contents beyond the matched token. Standard library only; makes no network calls; writes nothing.
"""
from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from pathlib import Path

TEXT_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".md", ".json", ".yml", ".yaml", ".sh", ".toml",
            ".html", ".css", ".sql", ".ini", ".txt", ".cfg", ".mako", ".ps1", ".example"}
SKIP_NAMES = {"package-lock.json", "yarn.lock", "poetry.lock", "go.sum", "pnpm-lock.yaml"}
MAX_BYTES = 1_000_000
JUNK_LINE = re.compile(r"^[\s#\-=*/`|:_.~+<>!\[\](){}]*$")
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{9,}")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", check=True).stdout


def norm(line: str) -> str:
    return " ".join(line.split())


BOILERPLATE = re.compile(r"^(from \S+ import |import \S+)")


def interesting(line: str) -> bool:
    n = norm(line)
    if BOILERPLATE.match(n):
        return False
    return len(n) >= 30 and len(n.split()) >= 3 and not JUNK_LINE.match(n)


def distinctive(name: str) -> bool:
    return len(name) >= 10 and (("_" in name.strip("_")) or re.search(r"[a-z][A-Z]", name) is not None)


def private_material(repo: Path):
    lines, idents, routes, envs = set(), set(), set(), set()
    for rel in git(repo, "ls-files").splitlines():
        p = repo / rel
        if p.name in SKIP_NAMES or p.suffix.lower() not in TEXT_EXT and not p.name.endswith(".env.example"):
            continue
        try:
            if p.stat().st_size > MAX_BYTES:
                continue
            text = p.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            continue
        for ln in text.splitlines():
            if interesting(ln):
                lines.add(norm(ln))
        if p.suffix == ".py":
            try:
                for n in ast.walk(ast.parse(text)):
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and distinctive(n.name):
                        idents.add(n.name)
                    if isinstance(n, ast.Assign):
                        for t in n.targets:
                            if isinstance(t, ast.Name) and t.id.isupper() and len(t.id) >= 10:
                                idents.add(t.id)
            except SyntaxError:
                pass
        elif p.suffix in {".js", ".jsx", ".ts", ".tsx", ".go"}:
            for m in re.finditer(r"(?:function|const|class|func)\s+([A-Za-z_][A-Za-z0-9_]{9,})", text):
                if distinctive(m.group(1)):
                    idents.add(m.group(1))
        for m in re.finditer(r"""["'](/api/[A-Za-z0-9_\-/{}.]{6,})["']""", text):
            routes.add(m.group(1))
        if p.name.endswith(".env.example"):
            for m in re.finditer(r"^\s*#?\s*([A-Z][A-Z0-9_]{5,})\s*=", text, re.M):
                envs.add(m.group(1))
    return lines, idents, routes, envs


def public_files(pub: Path):
    for p in sorted(pub.rglob("*")):
        if ".git" in p.parts or not p.is_file():
            continue
        if p.suffix.lower() in TEXT_EXT or p.name in {"CODEOWNERS", "LICENSE"}:
            try:
                yield p, p.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError):
                continue


def history_added(pub: Path, rev: str = "--all"):
    """Yield (label, text) for each file's added lines across all commits."""
    try:
        out = git(pub, "log", rev, "-p", "--no-color", "-U0", "--format=commit %H")
    except subprocess.CalledProcessError:
        return
    commit, file, buf = "", "", []
    def flush():
        if buf:
            yield f"history {commit[:8]}:{file}", "\n".join(buf)
    for ln in out.splitlines():
        if ln.startswith("commit "):
            yield from flush(); buf.clear(); commit = ln.split()[1]
        elif ln.startswith("+++ "):
            yield from flush(); buf.clear(); file = ln[6:] if ln.startswith("+++ b/") else ln[4:]
        elif ln.startswith("+") and not ln.startswith("+++"):
            buf.append(ln[1:])
    yield from flush()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--private", required=True)
    ap.add_argument("--public", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--history", action="store_true")
    ap.add_argument("--rev", default="--all", help="with --history: revision range to scan, e.g. HEAD or origin/main..HEAD (default: all refs)")
    ap.add_argument("--allow", default="", help="comma-separated identifiers reviewed and accepted as generic")
    a = ap.parse_args()
    priv, pub = Path(a.private).resolve(), Path(a.public).resolve()
    allow = {x for x in a.allow.split(",") if x}
    lines, idents, routes, envs = private_material(priv)
    names = (idents | envs) - allow
    print(f"private material: {len(lines)} lines, {len(idents)} identifiers, {len(routes)} routes, {len(envs)} env names")

    sources = list(public_files(pub))
    if a.history:
        root = pub if (pub / ".git").exists() else next((p for p in pub.parents if (p / ".git").exists()), pub)
        sources += list(history_added(root, a.rev))
    findings = []
    for label, text in ((str(p.relative_to(pub)) if isinstance(p, Path) else p, t) for p, t in sources):
        for i, ln in enumerate(text.splitlines(), 1):
            if interesting(ln) and norm(ln) in lines:
                findings.append((label, i, "LINE", norm(ln)[:100]))
        for m in IDENT.finditer(text):
            if m.group(0) in names:
                findings.append((label, text.count("\n", 0, m.start()) + 1, "IDENT", m.group(0)))
        for r in routes:
            if r in text:
                findings.append((label, text.count("\n", 0, text.index(r)) + 1, "ROUTE", r))
    seen = set()
    for f in findings:
        if f not in seen:
            seen.add(f)
            print(f"LEAK? {f[0]}:{f[1]} [{f[2]}] {f[3]}")
    print(f"scanned {len(sources)} public sources{' (incl. git history)' if a.history else ''}: "
          f"{len(seen)} finding(s)")
    print("RESULT:", "CLEAN" if not seen else "REVIEW FINDINGS")
    return 0 if not seen else 1


if __name__ == "__main__":
    sys.exit(main())
