# -*- coding: utf-8 -*-
"""
Module A: Deterministic environment, Git snapshot, tech stack, shallow tree,
and changed-file symbol skeleton probe.

Pure Python 3 standard library. Budget target for rendered section: <= 600 tokens.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import env_profile
from .token_utils import normalize_rel_path

IGNORED_DIRS = {
    ".git",
    "node_modules",
    "dist",
    "build",
    "out",
    "target",
    "__pycache__",
    ".venv",
    "venv",
    "env",
    ".handoff",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".next",
    ".nuxt",
    ".turbo",
    "coverage",
    ".idea",
    ".vscode",
    "vendor",
    "bin",
    "obj",
}

SOURCE_EXTS = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".mjs",
    ".cjs",
    ".go",
    ".rs",
    ".java",
    ".kt",
    ".cs",
    ".cpp",
    ".cc",
    ".c",
    ".h",
    ".hpp",
    ".rb",
    ".php",
    ".swift",
}

MAX_SYMBOL_FILES = 6
MAX_SYMBOLS_PER_FILE = 14
MAX_RAW_SYMBOLS_SCAN = 500
MAX_TREE_LINES = 60
MAX_STATUS_LINES = 25
MAX_DIRTY_FILES = 200

_DIFF_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _run_git(
    workspace: Path,
    args: Sequence[str],
    timeout: float = 5.0,
    strip_output: bool = True,
) -> Tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0:
            out = proc.stdout.strip() if strip_output else proc.stdout.rstrip("\r\n")
            return True, out
        return False, proc.stderr.strip()
    except Exception as exc:
        return False, str(exc)


def _probe_git_diff_line_ranges(workspace: Path) -> Dict[str, List[List[int]]]:
    """
    Lightweight pure-stdlib parser for uncommitted `git diff` (unstaged + staged)
    added/modified/deleted line intervals per workspace-relative POSIX path.
    Degrades gracefully to `{}` on non-git repos, errors, or timeouts.
    """
    ranges_by_file: Dict[str, List[List[int]]] = {}
    for diff_args in (["diff", "-U0", "--no-color"], ["diff", "--cached", "-U0", "--no-color"]):
        ok, out = _run_git(workspace, diff_args, timeout=5.0, strip_output=False)
        if not ok or not out:
            continue
        cur_file = ""
        for ln in out.splitlines():
            if ln.startswith("+++ "):
                raw_path = ln[4:].strip()
                if raw_path == "/dev/null":
                    cur_file = ""
                    continue
                if raw_path.startswith('"') and raw_path.endswith('"'):
                    raw_path = raw_path[1:-1]
                if raw_path.startswith("b/"):
                    raw_path = raw_path[2:]
                cur_file = normalize_rel_path(raw_path)
            elif ln.startswith("@@ ") and cur_file:
                m = _DIFF_HUNK_RE.match(ln)
                if not m:
                    continue
                start = int(m.group(1))
                count = int(m.group(2)) if m.group(2) is not None else 1
                if count == 0:
                    if start > 0:
                        ranges_by_file.setdefault(cur_file, []).append([start, start])
                else:
                    ranges_by_file.setdefault(cur_file, []).append([start, start + count - 1])
    return ranges_by_file


def _probe_git(workspace: Path) -> Dict[str, Any]:
    ok, inside = _run_git(workspace, ["rev-parse", "--is-inside-work-tree"])
    if not ok or inside.lower() != "true":
        return {
            "is_git_repo": False,
            "branch": "",
            "head_commit": "",
            "recent_commits": [],
            "status_short": [],
            "status_total": 0,
            "diff_stat": "",
            "dirty_files": [],
            "recent_commit_files": [],
            "changed_files": [],
            "diff_line_ranges": {},
        }

    ok_b, branch = _run_git(workspace, ["rev-parse", "--abbrev-ref", "HEAD"])
    ok_h, head_commit = _run_git(workspace, ["rev-parse", "--short", "HEAD"])
    ok_log, log_out = _run_git(workspace, ["log", "-n", "5", "--oneline"])
    ok_st, status_out = _run_git(workspace, ["status", "--short", "-uall"], strip_output=False)
    ok_por, porcelain_out = _run_git(workspace, ["status", "--porcelain", "-uall"], strip_output=False)
    ok_d1, diff_unstaged = _run_git(workspace, ["diff", "--stat"])
    ok_d2, diff_staged = _run_git(workspace, ["diff", "--cached", "--stat"])

    recent_commits = [ln.strip() for ln in log_out.splitlines() if ln.strip()] if ok_log else []
    status_lines: List[str] = []
    if ok_st and status_out:
        for ln in status_out.splitlines():
            clean_ln = ln.rstrip()
            if not clean_ln:
                continue
            path_preview = normalize_rel_path(clean_ln[3:].strip().strip('"')) if len(clean_ln) >= 4 else ""
            if path_preview == ".handoff" or path_preview.startswith(".handoff/"):
                continue
            status_lines.append(clean_ln)

    dirty_files: List[str] = []
    if ok_por and porcelain_out:
        for ln in porcelain_out.splitlines():
            if len(ln) < 4:
                continue
            path_part = ln[3:].strip()
            if " -> " in path_part:
                path_part = path_part.split(" -> ", 1)[1].strip()
            norm = normalize_rel_path(path_part.strip('"'))
            if norm and norm != ".handoff" and not norm.startswith(".handoff/"):
                dirty_files.append(norm)
                if len(dirty_files) >= MAX_DIRTY_FILES:
                    break

    recent_commit_files: List[str] = []
    ok_cf, cf_out = _run_git(workspace, ["log", "-n", "3", "--name-only", "--pretty=format:"])
    if ok_cf and cf_out:
        seen_cf = set()
        for ln in cf_out.splitlines():
            norm = normalize_rel_path(ln.strip())
            if norm and norm not in seen_cf and not norm.startswith(".handoff/"):
                seen_cf.add(norm)
                recent_commit_files.append(norm)

    changed_files: List[str] = []
    seen_all = set()
    for p in dirty_files + recent_commit_files:
        if p not in seen_all:
            seen_all.add(p)
            changed_files.append(p)

    diff_parts = []
    if ok_d1 and diff_unstaged:
        diff_parts.append(diff_unstaged)
    if ok_d2 and diff_staged:
        diff_parts.append(f"[staged]\n{diff_staged}")
    diff_stat = "\n".join(diff_parts).strip()

    diff_line_ranges = _probe_git_diff_line_ranges(workspace) if dirty_files else {}

    return {
        "is_git_repo": True,
        "branch": branch if ok_b else "",
        "head_commit": head_commit if ok_h else "",
        "recent_commits": recent_commits[:5],
        "status_short": status_lines[:MAX_STATUS_LINES],
        "status_total": len(status_lines),
        "diff_stat": diff_stat,
        "dirty_files": dirty_files,
        "recent_commit_files": recent_commit_files,
        "changed_files": changed_files,
        "diff_line_ranges": diff_line_ranges,
    }


def _read_text_safe(path: Path, max_bytes: int = 128_000) -> str:
    try:
        raw = path.read_bytes()[:max_bytes]
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace")
    except Exception:
        return ""


def _probe_tech_stack(workspace: Path) -> Dict[str, Any]:
    stacks: List[str] = []
    pkg_managers: List[str] = []
    commands: Dict[str, str] = {}
    markers: List[str] = []

    lock_map = {
        "pnpm-lock.yaml": "pnpm",
        "yarn.lock": "yarn",
        "package-lock.json": "npm",
        "bun.lockb": "bun",
        "uv.lock": "uv",
        "poetry.lock": "poetry",
        "Pipfile.lock": "pipenv",
        "Cargo.lock": "cargo",
    }
    for lf, pm in lock_map.items():
        if (workspace / lf).is_file():
            pkg_managers.append(pm)

    pkg_json = workspace / "package.json"
    if pkg_json.is_file():
        markers.append("package.json")
        stacks.append("Node/JS")
        try:
            data = json.loads(_read_text_safe(pkg_json))
            deps = {}
            deps.update(data.get("dependencies") or {})
            deps.update(data.get("devDependencies") or {})
            if "typescript" in deps or (workspace / "tsconfig.json").is_file():
                stacks.append("TypeScript")
            engines = data.get("engines") or {}
            if isinstance(engines, dict) and engines.get("node"):
                stacks.append(f"node {engines['node']}")
            scripts = data.get("scripts") or {}
            pm = next((p for p in pkg_managers if p in ("pnpm", "yarn", "bun", "npm")), "npm")
            for key in ("dev", "build", "test", "lint", "typecheck", "start"):
                if key in scripts and isinstance(scripts[key], str):
                    commands[key] = f"{pm} run {key}" if pm != "npm" or key != "test" else "npm test"
        except Exception:
            pass

    pyproject = workspace / "pyproject.toml"
    if pyproject.is_file():
        markers.append("pyproject.toml")
        stacks.append("Python")
        txt = _read_text_safe(pyproject)
        m_py = re.search(r'requires-python\s*=\s*["\']([^"\']+)["\']', txt)
        if m_py:
            stacks.append(f"python {m_py.group(1)}")
        if "pytest" in txt.lower() and "test" not in commands:
            commands["test"] = "pytest"
        if "ruff" in txt.lower() and "lint" not in commands:
            commands["lint"] = "ruff check ."
    elif (workspace / "requirements.txt").is_file() or (workspace / "setup.py").is_file():
        markers.append("requirements.txt" if (workspace / "requirements.txt").is_file() else "setup.py")
        stacks.append("Python")
    elif (workspace / "scripts" / "run_python.cmd").is_file():
        markers.append("scripts/run_python.cmd")
        stacks.append("Python (stdlib via run_python.cmd)")
        if "test" not in commands and (workspace / "tests").is_dir():
            commands["test"] = "scripts\\run_python.cmd -m unittest discover -s tests -v"

    if (workspace / "Cargo.toml").is_file():
        markers.append("Cargo.toml")
        stacks.append("Rust")
        commands.setdefault("build", "cargo build")
        commands.setdefault("test", "cargo test")
        commands.setdefault("lint", "cargo clippy")

    go_mod = workspace / "go.mod"
    if go_mod.is_file():
        markers.append("go.mod")
        txt = _read_text_safe(go_mod, max_bytes=8192)
        m_go = re.search(r"^go\s+(\S+)", txt, re.M)
        stacks.append(f"Go {m_go.group(1)}" if m_go else "Go")
        commands.setdefault("build", "go build ./...")
        commands.setdefault("test", "go test ./...")

    makefile = workspace / "Makefile"
    if makefile.is_file():
        markers.append("Makefile")
        txt = _read_text_safe(makefile, max_bytes=16384)
        for tgt in ("dev", "build", "test", "lint"):
            if re.search(rf"^{tgt}\s*:", txt, re.M) and tgt not in commands:
                commands[tgt] = f"make {tgt}"

    if (workspace / "Dockerfile").is_file():
        markers.append("Dockerfile")
        stacks.append("Docker")

    if (workspace / "pom.xml").is_file():
        markers.append("pom.xml")
        stacks.extend(["Java", "Maven"])
        commands.setdefault("build", "mvn package")
        commands.setdefault("test", "mvn test")
    elif (workspace / "build.gradle").is_file() or (workspace / "build.gradle.kts").is_file():
        g_marker = "build.gradle.kts" if (workspace / "build.gradle.kts").is_file() else "build.gradle"
        markers.append(g_marker)
        stacks.extend(["Java", "Gradle"])
        commands.setdefault("build", "gradle build")
        commands.setdefault("test", "gradle test")

    if (workspace / "CMakeLists.txt").is_file():
        markers.append("CMakeLists.txt")
        stacks.extend(["C/C++", "CMake"])
    if (workspace / "vcpkg.json").is_file():
        markers.append("vcpkg.json")
        stacks.append("C/C++")
    if (workspace / "meson.build").is_file():
        markers.append("meson.build")
        stacks.append("C/C++")
    if any(workspace.glob("*.sln")) or any(workspace.glob("*.vcxproj")):
        stacks.append("C/C++")

    if (workspace / "plugin.json").is_file():
        markers.append("plugin.json")
        stacks.append("Antigravity Plugin")

    def _uniq(seq: List[str]) -> List[str]:
        out, seen = [], set()
        for item in seq:
            if item not in seen:
                seen.add(item)
                out.append(item)
        return out

    return {
        "stacks": _uniq(stacks),
        "package_managers": _uniq(pkg_managers),
        "markers": _uniq(markers),
        "commands": commands,
    }


def _probe_shallow_tree(workspace: Path, max_depth: int = 2, max_lines: int = MAX_TREE_LINES) -> List[str]:
    lines: List[str] = []

    def _walk(cur: Path, depth: int, prefix: str) -> None:
        if depth > max_depth or len(lines) >= max_lines:
            return
        try:
            entries = list(cur.iterdir())
        except Exception:
            return
        dirs = sorted(
            [e for e in entries if e.is_dir() and e.name not in IGNORED_DIRS],
            key=lambda p: p.name.lower(),
        )
        files = sorted(
            [e for e in entries if e.is_file() and e.name not in IGNORED_DIRS],
            key=lambda p: p.name.lower(),
        )
        ordered = dirs + files
        for idx, entry in enumerate(ordered):
            if len(lines) >= max_lines:
                remaining = len(ordered) - idx
                if remaining > 0:
                    lines.append(f"{prefix}... (+{remaining} more)")
                return
            suffix = "/" if entry.is_dir() else ""
            lines.append(f"{prefix}{entry.name}{suffix}")
            if entry.is_dir() and depth < max_depth:
                _walk(entry, depth + 1, prefix + "  ")

    _walk(workspace, 1, "")
    return lines


def _is_public_symbol(sym: Dict[str, Any]) -> bool:
    """Return True if a top-level symbol or class method is public (no `_`-prefixed segment)."""
    name = str(sym.get("name") or "").strip()
    if not name:
        return False
    return all(part and not part.startswith("_") for part in name.split("."))


def _symbol_intersects_ranges(
    sym: Dict[str, Any],
    changed_lines: Optional[Sequence[Sequence[int]]],
) -> bool:
    if not changed_lines:
        return False
    try:
        s_start = int(sym.get("start_line") or 0)
        s_end = int(sym.get("end_line") or s_start)
    except Exception:
        return False
    if s_end < s_start:
        s_end = s_start
    for item in changed_lines:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        try:
            r_start = int(item[0])
            r_end = int(item[1])
        except Exception:
            continue
        if s_start <= r_end and r_start <= s_end:
            return True
    return False


def select_priority_symbols(
    symbols: Sequence[Dict[str, Any]],
    max_symbols: int = MAX_SYMBOLS_PER_FILE,
    changed_lines: Optional[Sequence[Sequence[int]]] = None,
) -> List[Dict[str, Any]]:
    """
    Select up to `max_symbols` using strict priority buckets, then sort the chosen
    symbols by source line order for readable skeleton display:
      1. Symbols intersecting uncommitted `git diff` lines (public first, then internal)
      2. Public classes, functions, and class methods (non-`_`-prefixed)
      3. Remaining `_`-prefixed internal helpers by line order
    """
    if max_symbols <= 0 or not symbols:
        return []

    scored: List[Tuple[int, int, int, int, Dict[str, Any]]] = []
    for idx, sym in enumerate(symbols):
        if not isinstance(sym, dict):
            continue
        diff_hit = bool(sym.get("diff_hit", False)) or _symbol_intersects_ranges(sym, changed_lines)
        is_pub = _is_public_symbol(sym)
        if diff_hit and is_pub:
            tier = 0
        elif diff_hit:
            tier = 1
        elif is_pub:
            tier = 2
        else:
            tier = 3
        try:
            start_ln = int(sym.get("start_line") or 0)
        except Exception:
            start_ln = 0
        try:
            end_ln = int(sym.get("end_line") or start_ln)
        except Exception:
            end_ln = start_ln
        entry = dict(sym)
        if diff_hit:
            entry["diff_hit"] = True
        scored.append((tier, start_ln, end_ln, idx, entry))

    scored.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    chosen = scored[:max_symbols]
    # Re-sort chosen symbols by ascending source line number for clean display
    chosen.sort(key=lambda item: (item[1], item[2], item[3]))
    return [item[4] for item in chosen]


def _extract_python_symbols(
    text: str,
    max_symbols: Optional[int] = MAX_SYMBOLS_PER_FILE,
    changed_lines: Optional[Sequence[Sequence[int]]] = None,
) -> List[Dict[str, Any]]:
    symbols: List[Dict[str, Any]] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return _extract_regex_symbols(text, ".py", max_symbols=max_symbols, changed_lines=changed_lines)

    for node in tree.body:
        if len(symbols) >= MAX_RAW_SYMBOLS_SCAN:
            break
        if isinstance(node, ast.ClassDef):
            end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
            symbols.append({"kind": "class", "name": node.name, "start_line": node.lineno, "end_line": end_ln})
            for sub in node.body:
                if len(symbols) >= MAX_RAW_SYMBOLS_SCAN:
                    break
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if sub.name.startswith("__") and sub.name != "__init__":
                        continue
                    s_end = getattr(sub, "end_lineno", sub.lineno) or sub.lineno
                    symbols.append({
                        "kind": "method",
                        "name": f"{node.name}.{sub.name}",
                        "start_line": sub.lineno,
                        "end_line": s_end,
                    })
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
            symbols.append({"kind": "def", "name": node.name, "start_line": node.lineno, "end_line": end_ln})

    if max_symbols is None:
        return symbols
    return select_priority_symbols(symbols, max_symbols=max_symbols, changed_lines=changed_lines)


def _estimate_brace_end_line(lines: List[str], start_idx: int) -> int:
    depth = 0
    saw_open = False
    max_scan = min(len(lines), start_idx + 400)
    for i in range(start_idx, max_scan):
        ln = lines[i]
        opens = ln.count("{")
        closes = ln.count("}")
        if opens > 0:
            saw_open = True
        depth += opens - closes
        if saw_open and depth <= 0:
            return i + 1
    return start_idx + 1


def _extract_regex_symbols(
    text: str,
    ext: str,
    max_symbols: Optional[int] = MAX_SYMBOLS_PER_FILE,
    changed_lines: Optional[Sequence[Sequence[int]]] = None,
) -> List[Dict[str, Any]]:
    lines = text.splitlines()
    symbols: List[Dict[str, Any]] = []

    if ext in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"):
        patterns = [
            ("class", re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")),
            ("interface", re.compile(r"^\s*(?:export\s+)?interface\s+([A-Za-z_$][\w$]*)")),
            ("type", re.compile(r"^\s*(?:export\s+)?type\s+([A-Za-z_$][\w$]*)\s*=")),
            ("fn", re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)")),
            ("fn", re.compile(r"^\s*(?:export\s+)?const\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\([^)]*\)\s*(?::[^=]+)?=>")),
        ]
    elif ext == ".go":
        patterns = [
            ("type", re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+(?:struct|interface)\b")),
            ("fn", re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*\(")),
        ]
    elif ext == ".rs":
        patterns = [
            ("struct", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait)\s+([A-Za-z_]\w*)")),
            ("fn", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)")),
        ]
    elif ext == ".py":
        patterns = [
            ("class", re.compile(r"^class\s+([A-Za-z_]\w*)")),
            ("def", re.compile(r"^(?:async\s+)?def\s+([A-Za-z_]\w*)")),
        ]
    else:
        patterns = [
            ("class", re.compile(r"^\s*(?:public|private|protected|internal)?\s*(?:class|struct|interface)\s+([A-Za-z_]\w*)")),
            ("fn", re.compile(r"^\s*(?:public|private|protected|static|async|\w+[\w<>\[\]*&\s]+)\s+([A-Za-z_]\w*)\s*\([^;]*\)\s*\{")),
        ]

    for idx, ln in enumerate(lines):
        if len(symbols) >= MAX_RAW_SYMBOLS_SCAN:
            break
        for kind, pat in patterns:
            m = pat.match(ln)
            if m:
                end_ln = _estimate_brace_end_line(lines, idx) if ext != ".py" else idx + 1
                symbols.append({
                    "kind": kind,
                    "name": m.group(1),
                    "start_line": idx + 1,
                    "end_line": end_ln,
                })
                break

    if max_symbols is None:
        return symbols
    return select_priority_symbols(symbols, max_symbols=max_symbols, changed_lines=changed_lines)


def extract_file_symbols(
    file_path: Path,
    max_symbols: int = MAX_SYMBOLS_PER_FILE,
    changed_lines: Optional[Sequence[Sequence[int]]] = None,
) -> List[Dict[str, Any]]:
    """Extract exported/top-level symbol names and line ranges prioritized by diff overlap and visibility."""
    if not file_path.is_file():
        return []
    ext = file_path.suffix.lower()
    if ext not in SOURCE_EXTS:
        return []
    text = _read_text_safe(file_path)
    if not text:
        return []
    if ext == ".py":
        return _extract_python_symbols(text, max_symbols=max_symbols, changed_lines=changed_lines)
    return _extract_regex_symbols(text, ext, max_symbols=max_symbols, changed_lines=changed_lines)


def _probe_changed_symbols(
    workspace: Path,
    changed_files: List[str],
    max_files: int = MAX_SYMBOL_FILES,
    diff_line_ranges: Optional[Dict[str, List[List[int]]]] = None,
) -> List[Dict[str, Any]]:
    candidates: List[str] = []
    for rel in changed_files:
        p = workspace / rel
        if p.is_file() and p.suffix.lower() in SOURCE_EXTS:
            candidates.append(rel)

    if not candidates:
        for root, dirs, files in os.walk(workspace):
            rel_root = Path(root).relative_to(workspace)
            depth = len(rel_root.parts)
            dirs[:] = [d for d in sorted(dirs) if d not in IGNORED_DIRS]
            if depth > 2:
                dirs[:] = []
                continue
            for fn in sorted(files):
                fp = Path(root) / fn
                if fp.suffix.lower() in SOURCE_EXTS:
                    candidates.append(normalize_rel_path(str(fp.relative_to(workspace))))
                    if len(candidates) >= max_files:
                        break
            if len(candidates) >= max_files:
                break

    ranges_map = diff_line_ranges or {}
    results: List[Dict[str, Any]] = []
    for rel in candidates[:max_files]:
        fp = workspace / rel
        syms = extract_file_symbols(fp, changed_lines=ranges_map.get(rel))
        if syms:
            results.append({"path": rel, "symbols": syms})
    return results


def probe_workspace(workspace_root: Path) -> Dict[str, Any]:
    """
    Probe target workspace deterministically and return structured snapshot:
      - workspace_root (str)
      - git (branch, head_commit, recent_commits, status_short, diff_stat, changed_files, diff_line_ranges)
      - tech_stack (stacks, package_managers, markers, commands)
      - shallow_tree (2-level filtered lines)
      - file_symbols (up to 6 changed/core source files with priority-ranked line-ranged symbols)
      - changed_files (normalized POSIX relative paths for Module D pitfall activation)
    """
    ws = Path(workspace_root).resolve()
    git_info = _probe_git(ws)
    tech_stack = _probe_tech_stack(ws)
    shallow_tree = _probe_shallow_tree(ws, max_depth=2)
    file_symbols = _probe_changed_symbols(
        ws,
        git_info["changed_files"],
        diff_line_ranges=git_info.get("diff_line_ranges"),
    )
    host_env = env_profile.resolve_host_env(
        ws,
        tech_stack=tech_stack,
        is_git_repo=bool(git_info.get("is_git_repo")),
    )

    return {
        "workspace_root": str(ws),
        "git": git_info,
        "tech_stack": tech_stack,
        "host_env": host_env,
        "shallow_tree": shallow_tree,
        "file_symbols": file_symbols,
        "changed_files": git_info["changed_files"],
    }
