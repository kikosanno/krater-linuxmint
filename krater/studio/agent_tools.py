#!/usr/bin/env python3
"""Workspace-jailed local coding agent tools for Krater Studio's Native Agent Mode."""
import difflib
import json
import os
import re
import shutil
import signal
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

BWRAP_BIN = shutil.which("bwrap")

MAX_READ_CHARS = 32000
MAX_CMD_OUTPUT = 16000
MAX_DIFF_LINES = 48
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", ".rocm", ".cache", "build", "build-asan", "build-tsan"}

WEB_SEARCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": "Search the web through the user's opt-in local SearXNG instance (returns up to 5 snippets).",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
            },
            "required": ["query"],
        },
    },
}

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files and directories inside the workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path inside workspace (default '.')"},
                    "max_depth": {"type": "integer", "description": "Max directory depth (1-5, default 3)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_files",
            "description": "Search for a text or regex pattern across files in the workspace (falls back to literal substring search automatically if pattern is not valid regex).",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Regex or literal code substring to search for"},
                    "path": {"type": "string", "description": "Relative subdirectory or file (default '.')"},
                    "case_sensitive": {"type": "boolean", "description": "Case-sensitive match (default true)"},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file with line numbers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path to the file inside workspace"},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)"},
                    "end_line": {"type": "integer", "description": "1-based inclusive end line (default 400)"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a file inside the workspace (creates parent directories automatically).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path inside workspace"},
                    "content": {"type": "string", "description": "Full text content to write"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Replace an exact string in an existing file inside the workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path inside workspace"},
                    "target": {"type": "string", "description": "Exact existing text to replace"},
                    "replacement": {"type": "string", "description": "Replacement text"},
                },
                "required": ["path", "target", "replacement"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run a shell command inside the workspace directory (e.g. build scripts, compilers, tests).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Bash command to execute"},
                    "timeout": {"type": "integer", "description": "Timeout in seconds (default 60, max 120)"},
                },
                "required": ["command"],
            },
        },
    },
]


def _resolve_in_workspace(workspace: Path, rel_path: str) -> Path:
    ws = workspace.resolve()
    raw = (rel_path or ".").strip()
    candidate = (ws / raw).resolve() if not os.path.isabs(raw) else Path(raw).resolve()
    if candidate != ws and ws not in candidate.parents:
        raise ValueError(f"Path '{rel_path}' is outside the active workspace '{ws}'")
    return candidate


def _is_binary_file(fp: Path) -> bool:
    try:
        with open(fp, "rb") as f:
            chunk = f.read(4096)
        return b"\x00" in chunk
    except OSError:
        return False


def _make_diff(old_text: str, new_text: str, rel_label: str) -> tuple[str, int, int]:
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    raw_diff = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{rel_label}",
            tofile=f"b/{rel_label}",
            lineterm="",
            n=2,
        )
    )
    added = sum(1 for ln in raw_diff if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in raw_diff if ln.startswith("-") and not ln.startswith("---"))
    if len(raw_diff) > MAX_DIFF_LINES:
        shown = raw_diff[:MAX_DIFF_LINES] + [f"... ({len(raw_diff) - MAX_DIFF_LINES} more diff lines)"]
    else:
        shown = raw_diff
    return "\n".join(shown), added, removed


def execute_web_search(searx_url: str, query: str) -> dict:
    q = (query or "").strip()
    if not q:
        return {"ok": False, "summary": "web_search (empty query)", "output": "Error: query is required."}
    parsed = urllib.parse.urlparse((searx_url or "").strip())
    if parsed.scheme not in ("http", "https") or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        return {
            "ok": False,
            "summary": "web_search blocked (non-local URL)",
            "output": "Error: SearXNG URL must point to a local loopback host (127.0.0.1 or localhost).",
        }
    endpoint = f"{parsed.scheme}://{parsed.netloc}{parsed.path.rstrip('/')}/search?{urllib.parse.urlencode({'q': q, 'format': 'json'})}"
    try:
        req = urllib.request.Request(endpoint, headers={"Accept": "application/json", "User-Agent": "KraterStudio/1.0"})
        with urllib.request.urlopen(req, timeout=12) as r:
            data = json.loads(r.read().decode("utf-8", errors="replace"))
        results = (data.get("results") or [])[:5]
        if not results:
            return {"ok": True, "summary": f"web_search '{q[:32]}': 0 results", "output": "No results found."}
        lines = []
        for i, item in enumerate(results, 1):
            title = (item.get("title") or "").strip()
            url = (item.get("url") or "").strip()
            snippet = (item.get("content") or "").strip()[:280]
            lines.append(f"{i}. {title}\n   {url}\n   {snippet}")
        return {"ok": True, "summary": f"web_search '{q[:32]}': {len(results)} snippets", "output": "\n\n".join(lines)}
    except Exception as exc:
        return {"ok": False, "summary": "web_search failed", "output": f"Error contacting local SearXNG at {searx_url}: {exc}"}


def execute_tool(workspace_str: str, name: str, args: dict, searx_url: str = "", sandbox: bool = True) -> dict:
    if name == "web_search":
        if not searx_url:
            return {"ok": False, "summary": "web_search disabled", "output": "Error: Local SearXNG web search is disabled."}
        return execute_web_search(searx_url, str(args.get("query", "")))
    if not workspace_str or not workspace_str.strip():
        return {"ok": False, "summary": f"{name}: no workspace", "output": "Error: Set a workspace folder first."}
    ws = Path(os.path.expanduser(workspace_str.strip())).resolve()
    if not ws.is_dir():
        return {"ok": False, "summary": f"{name}: invalid workspace", "output": f"Error: Workspace directory does not exist: {ws}"}

    try:
        if name == "list_files":
            rel = str(args.get("path", ".") or ".")
            depth = max(1, min(int(args.get("max_depth", 3) or 3), 5))
            root = _resolve_in_workspace(ws, rel)
            if not root.exists():
                return {"ok": False, "summary": f"list_files {rel} (not found)", "output": f"Path not found: {rel}"}
            lines = []
            base_depth = len(root.parts)
            for dirpath, dirnames, filenames in os.walk(root):
                cur = Path(dirpath)
                d = len(cur.parts) - base_depth
                dirnames[:] = sorted(x for x in dirnames if x not in SKIP_DIRS)
                if d >= depth:
                    dirnames[:] = []
                for dn in dirnames:
                    lines.append(str((cur / dn).relative_to(ws)) + "/")
                for fn in sorted(filenames):
                    lines.append(str((cur / fn).relative_to(ws)))
                if len(lines) >= 300:
                    lines.append("... (truncated at 300 entries)")
                    break
            return {"ok": True, "summary": f"Listed {len(lines)} entries in {rel}", "output": "\n".join(lines) or "(empty directory)"}

        if name == "search_files":
            pattern = str(args.get("pattern", ""))
            rel = str(args.get("path", ".") or ".")
            case_sensitive = args.get("case_sensitive", True) is not False
            if not pattern:
                return {"ok": False, "summary": "search_files (empty pattern)", "output": "Error: pattern is required"}
            root = _resolve_in_workspace(ws, rel)
            flags = 0 if case_sensitive else re.IGNORECASE
            try:
                rx = re.compile(pattern, flags)
            except re.error:
                rx = re.compile(re.escape(pattern), flags)
            matches = []
            targets = [root] if root.is_file() else []
            if root.is_dir():
                for dp, dns, fns in os.walk(root):
                    dns[:] = sorted(x for x in dns if x not in SKIP_DIRS)
                    for fn in sorted(fns):
                        targets.append(Path(dp) / fn)
            for fp in targets:
                try:
                    if fp.stat().st_size > 1024 * 1024 or _is_binary_file(fp):
                        continue
                    text = fp.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for idx, line in enumerate(text.splitlines(), 1):
                    if rx.search(line):
                        matches.append(f"{fp.relative_to(ws)}:{idx}: {line[:200]}")
                        if len(matches) >= 80:
                            break
                if len(matches) >= 80:
                    matches.append("... (truncated at 80 matches)")
                    break
            shown_count = min(len(matches), 80)
            return {"ok": True, "summary": f"Search '{pattern[:36]}': {shown_count} matches", "output": "\n".join(matches) or "No matches found."}

        if name == "read_file":
            rel = str(args.get("path", ""))
            fp = _resolve_in_workspace(ws, rel)
            if not fp.is_file():
                return {"ok": False, "summary": f"read_file {rel} (missing)", "output": f"File not found: {rel}"}
            if _is_binary_file(fp):
                sz = fp.stat().st_size
                return {
                    "ok": False,
                    "summary": f"Skipped binary file {fp.relative_to(ws)} ({sz} B)",
                    "output": f"Cannot read binary file '{fp.relative_to(ws)}' ({sz} bytes) as text.",
                }
            start = max(1, int(args.get("start_line", 1) or 1))
            end = max(start, int(args.get("end_line", start + 399) or (start + 399)))
            all_lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
            total = len(all_lines)
            slice_lines = all_lines[start - 1 : min(end, total)]
            out = "\n".join(f"{i}: {ln}" for i, ln in enumerate(slice_lines, start))
            if len(out) > MAX_READ_CHARS:
                out = out[:MAX_READ_CHARS] + "\n... (truncated)"
            header = f"File: {fp.relative_to(ws)} (lines {start}-{min(end, total)} of {total})\n"
            return {"ok": True, "summary": f"Read {fp.relative_to(ws)} ({start}-{min(end, total)}/{total})", "output": header + out}

        if name == "write_file":
            rel = str(args.get("path", ""))
            content = str(args.get("content", ""))
            fp = _resolve_in_workspace(ws, rel)
            rel_label = str(fp.relative_to(ws))
            old_text = ""
            existed = fp.is_file() and not _is_binary_file(fp)
            if existed:
                try:
                    old_text = fp.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    existed = False
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
            nlines = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
            backup = {"path": rel_label, "existed": existed, "old_content": old_text if existed and len(old_text) <= 250000 else None}
            if existed and old_text != content:
                diff_txt, added, removed = _make_diff(old_text, content, rel_label)
                return {
                    "ok": True,
                    "summary": f"Updated {rel_label} (+{added} -{removed})",
                    "output": f"Successfully updated {rel_label} ({len(content)} bytes, +{added} -{removed} lines).",
                    "diff": diff_txt,
                    "backup": backup,
                }
            diff_preview = "\n".join(f"+{ln}" for ln in content.splitlines()[:28])
            if nlines > 28:
                diff_preview += f"\n... (+{nlines - 28} more lines)"
            return {
                "ok": True,
                "summary": f"Wrote {rel_label} (+{nlines} lines)",
                "output": f"Successfully wrote {rel_label} ({len(content)} bytes, {nlines} lines).",
                "diff": diff_preview,
                "backup": backup,
            }

        if name == "edit_file":
            rel = str(args.get("path", ""))
            target = str(args.get("target", ""))
            replacement = str(args.get("replacement", ""))
            fp = _resolve_in_workspace(ws, rel)
            if not fp.is_file():
                return {"ok": False, "summary": f"edit_file {rel} (missing)", "output": f"File not found: {rel}"}
            rel_label = str(fp.relative_to(ws))
            old = fp.read_text(encoding="utf-8")
            if not target or target not in old:
                return {"ok": False, "summary": f"edit_file {rel_label} (target not found)", "output": "Error: exact target string not found in file. Read the target lines first to verify exact whitespace."}
            count = old.count(target)
            new = old.replace(target, replacement)
            fp.write_text(new, encoding="utf-8")
            diff_txt, added, removed = _make_diff(old, new, rel_label)
            backup = {"path": rel_label, "existed": True, "old_content": old if len(old) <= 250000 else None}
            return {
                "ok": True,
                "summary": f"Edited {rel_label} (+{added} -{removed})",
                "output": f"Applied {count} replacement(s) in {rel_label} (+{added} -{removed} lines).",
                "diff": diff_txt,
                "backup": backup,
            }

        if name == "run_command":
            cmd = str(args.get("command", "")).strip()
            if not cmd:
                return {"ok": False, "summary": "run_command (empty)", "output": "Error: command is required"}
            timeout = max(5, min(int(args.get("timeout", 60) or 60), 120))
            short_cmd = cmd if len(cmd) <= 48 else cmd[:45] + "..."
            use_sandbox = bool(sandbox and BWRAP_BIN)
            if use_sandbox:
                # Kernel-level Linux sandbox: read-only host OS, writable ONLY in workspace + private /tmp, network isolated
                argv = [
                    BWRAP_BIN,
                    "--ro-bind", "/", "/",
                    "--dev", "/dev",
                    "--proc", "/proc",
                    "--tmpfs", "/tmp",
                    "--bind", str(ws), str(ws),
                    "--chdir", str(ws),
                    "--unshare-net",
                    "--die-with-parent",
                    "--",
                    "bash", "-lc", cmd,
                ]
            else:
                argv = ["bash", "-lc", cmd]
            proc = subprocess.Popen(
                argv,
                cwd=str(ws),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            try:
                stdout, stderr = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                    proc.communicate(timeout=1.5)
                except Exception:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        pass
                    proc.communicate()
                return {
                    "ok": False,
                    "summary": f"Timed out `{short_cmd}` ({timeout}s)",
                    "output": f"Error: command timed out after {timeout}s (process group terminated cleanly).",
                }
            combined = (stdout or "") + (("\n[stderr]\n" + stderr) if stderr else "")
            if len(combined) > MAX_CMD_OUTPUT:
                combined = combined[:MAX_CMD_OUTPUT] + "\n... (output truncated)"
            sb_tag = " [sandbox]" if use_sandbox else ""
            return {
                "ok": proc.returncode == 0,
                "summary": f"Ran `{short_cmd}`{sb_tag} (exit {proc.returncode})",
                "output": f"Exit code: {proc.returncode}\n{combined.strip()}",
                "sandboxed": use_sandbox,
            }

        return {"ok": False, "summary": f"Unknown tool: {name}", "output": f"Error: unknown tool '{name}'"}
    except Exception as exc:
        return {"ok": False, "summary": f"{name} failed", "output": f"Error: {exc}"}


def revert_backups(workspace_str: str, backups: list) -> dict:
    """Restore workspace-jailed file snapshots captured before an agent turn's write/edit calls."""
    if not workspace_str or not workspace_str.strip():
        return {"ok": False, "error": "No workspace specified"}
    ws = Path(os.path.expanduser(workspace_str.strip())).resolve()
    if not ws.is_dir():
        return {"ok": False, "error": f"Workspace does not exist: {ws}"}
    if not isinstance(backups, list) or not backups:
        return {"ok": False, "error": "No file backups to revert"}
    restored = []
    skipped = []
    for item in backups:
        try:
            rel = str(item.get("path", ""))
            fp = _resolve_in_workspace(ws, rel)
            existed = bool(item.get("existed", False))
            if not existed:
                if fp.is_file():
                    fp.unlink()
                    restored.append(f"deleted {rel}")
            else:
                old_c = item.get("old_content")
                if old_c is None:
                    skipped.append(f"{rel} (too large for inline snapshot)")
                    continue
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text(str(old_c), encoding="utf-8")
                restored.append(f"restored {rel}")
        except Exception as exc:
            skipped.append(f"{item.get('path', '?')}: {exc}")
    return {"ok": len(restored) > 0, "restored": restored, "skipped": skipped}
