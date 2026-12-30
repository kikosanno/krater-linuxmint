#!/usr/bin/env python3
"""Workspace-jailed local coding agent tools for Krater Studio's Native Agent Mode."""
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

MAX_READ_CHARS = 32000
MAX_CMD_OUTPUT = 16000
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", ".rocm", ".cache"}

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
            "description": "Search for a text or regex pattern across files in the workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Regex or substring to search for"},
                    "path": {"type": "string", "description": "Relative subdirectory or file (default '.')"},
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
        return {"ok": False, "summary": f"web_search failed", "output": f"Error contacting local SearXNG at {searx_url}: {exc}"}


def execute_tool(workspace_str: str, name: str, args: dict, searx_url: str = "") -> dict:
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
            if not pattern:
                return {"ok": False, "summary": "search_files (empty pattern)", "output": "Error: pattern is required"}
            root = _resolve_in_workspace(ws, rel)
            rx = re.compile(pattern)
            matches = []
            targets = [root] if root.is_file() else []
            if root.is_dir():
                for dp, dns, fns in os.walk(root):
                    dns[:] = sorted(x for x in dns if x not in SKIP_DIRS)
                    for fn in sorted(fns):
                        targets.append(Path(dp) / fn)
            for fp in targets:
                try:
                    if fp.stat().st_size > 1024 * 1024:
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
            return {"ok": True, "summary": f"Search '{pattern}': {len(matches)} matches", "output": "\n".join(matches) or "No matches found."}

        if name == "read_file":
            rel = str(args.get("path", ""))
            fp = _resolve_in_workspace(ws, rel)
            if not fp.is_file():
                return {"ok": False, "summary": f"read_file {rel} (missing)", "output": f"File not found: {rel}"}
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
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
            nlines = content.count("\n") + (1 if content else 0)
            return {"ok": True, "summary": f"Wrote {fp.relative_to(ws)} ({nlines} lines)", "output": f"Successfully wrote {fp.relative_to(ws)} ({len(content)} bytes, {nlines} lines)."}

        if name == "edit_file":
            rel = str(args.get("path", ""))
            target = str(args.get("target", ""))
            replacement = str(args.get("replacement", ""))
            fp = _resolve_in_workspace(ws, rel)
            if not fp.is_file():
                return {"ok": False, "summary": f"edit_file {rel} (missing)", "output": f"File not found: {rel}"}
            old = fp.read_text(encoding="utf-8")
            if not target or target not in old:
                return {"ok": False, "summary": f"edit_file {rel} (target not found)", "output": "Error: exact target string not found in file."}
            count = old.count(target)
            new = old.replace(target, replacement)
            fp.write_text(new, encoding="utf-8")
            return {"ok": True, "summary": f"Edited {fp.relative_to(ws)} ({count} replacement{'s' if count != 1 else ''})", "output": f"Applied {count} replacement(s) in {fp.relative_to(ws)}."}

        if name == "run_command":
            cmd = str(args.get("command", "")).strip()
            if not cmd:
                return {"ok": False, "summary": "run_command (empty)", "output": "Error: command is required"}
            timeout = max(5, min(int(args.get("timeout", 60) or 60), 120))
            proc = subprocess.run(
                ["bash", "-lc", cmd],
                cwd=str(ws),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            combined = (proc.stdout or "") + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
            if len(combined) > MAX_CMD_OUTPUT:
                combined = combined[:MAX_CMD_OUTPUT] + "\n... (output truncated)"
            short_cmd = cmd if len(cmd) <= 48 else cmd[:45] + "..."
            return {
                "ok": proc.returncode == 0,
                "summary": f"Ran `{short_cmd}` (exit {proc.returncode})",
                "output": f"Exit code: {proc.returncode}\n{combined.strip()}",
            }

        return {"ok": False, "summary": f"Unknown tool: {name}", "output": f"Error: unknown tool '{name}'"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "summary": f"{name} timed out", "output": "Error: command timed out."}
    except Exception as exc:
        return {"ok": False, "summary": f"{name} failed", "output": f"Error: {exc}"}
