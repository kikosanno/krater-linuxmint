#!/usr/bin/env python3
"""Workspace-jailed local coding agent tools for Krater Studio's Native Agent Mode."""
import base64
import difflib
import html.parser
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

BWRAP_BIN = shutil.which("bwrap")

MAX_READ_CHARS = 32000
MAX_WEB_CHARS = 28000
MAX_WEB_RAW_BYTES = 2 * 1024 * 1024
BLOCKED_LOOPBACK_PORTS = {8085, 8090, 4096}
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

WEB_TOOLS_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "fetch_webpage",
            "description": "Fetch and read a reference website, documentation page, GitHub file, or JSON endpoint as clean structured Markdown (auto-renders JS SPAs if needed).",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Full http:// or https:// URL to read"},
                    "render_js": {"type": "boolean", "description": "Force headless browser DOM rendering for JavaScript-heavy pages (default false)"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_webpage",
            "description": "Render a live webpage (reference site or local dev server) in an isolated headless browser at 1280x860, returning BOTH a visual PNG screenshot for vision inspection and the rendered page text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Full http:// or https:// URL to visually render and screenshot"},
                },
                "required": ["url"],
            },
        },
    },
]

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
            "name": "multi_edit_file",
            "description": "Apply multiple non-overlapping exact string replacements to a single file atomically in one call.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path inside workspace"},
                    "edits": {
                        "type": "array",
                        "description": "Ordered list of {target, replacement} edits to apply",
                        "items": {
                            "type": "object",
                            "properties": {
                                "target": {"type": "string", "description": "Exact existing text to replace"},
                                "replacement": {"type": "string", "description": "Replacement text"},
                            },
                            "required": ["target", "replacement"],
                        },
                    },
                },
                "required": ["path", "edits"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_plan",
            "description": "Create or update the live task checklist shown to the user during multi-step tasks (3-8 concise steps).",
            "parameters": {
                "type": "object",
                "properties": {
                    "steps": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string", "description": "Short imperative step title (2-7 words)"},
                                "status": {"type": "string", "enum": ["pending", "in_progress", "done", "failed"]},
                            },
                            "required": ["title", "status"],
                        },
                    },
                },
                "required": ["steps"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ask_user",
            "description": "Pause execution and ask the user a clarifying question (with optional quick-select choices) before making important decisions or risky changes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "Clear, concise question for the user"},
                    "options": {
                        "type": "array",
                        "description": "Optional 2-5 short selectable answer choices (the user can always type a custom answer too)",
                        "items": {"type": "string"},
                    },
                },
                "required": ["question"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_status",
            "description": "Inspect the current Git branch and modified/untracked files in the workspace.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_diff",
            "description": "Read the current unified Git diff in the workspace (optionally scoped to a relative file path).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Optional relative file path to diff"},
                    "staged": {"type": "boolean", "description": "Show staged (--cached) diff instead of working tree"},
                },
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


def _smart_replace_text(content: str, target: str, replacement: str, first_only: bool = False) -> tuple[str | None, int]:
    """Exact string replace with safe CRLF and trailing-whitespace fallback (only when unique)."""
    if not target:
        return None, 0
    if target in content:
        if first_only:
            return content.replace(target, replacement, 1), 1
        return content.replace(target, replacement), content.count(target)

    # Fallback 1: CRLF <-> LF line-ending normalization
    norm_t = target.replace("\r\n", "\n")
    if "\r\n" in content and norm_t in content.replace("\r\n", "\n"):
        crlf_t = norm_t.replace("\n", "\r\n")
        crlf_r = replacement.replace("\r\n", "\n").replace("\n", "\r\n")
        if crlf_t in content:
            if first_only:
                return content.replace(crlf_t, crlf_r, 1), 1
            return content.replace(crlf_t, crlf_r), content.count(crlf_t)

    # Fallback 2: Unique line-by-line match ignoring trailing spaces on each line (preserves leading indentation checks)
    c_lines = content.splitlines(keepends=True)
    t_lines = [ln.rstrip(" \t\r\n") for ln in norm_t.splitlines()]
    if not t_lines:
        return None, 0
    n_t = len(t_lines)
    c_stripped = [ln.rstrip(" \t\r\n") for ln in c_lines]
    hits = [i for i in range(len(c_stripped) - n_t + 1) if c_stripped[i : i + n_t] == t_lines]
    if len(hits) == 1:
        idx = hits[0]
        eol = "\r\n" if (c_lines[idx].endswith("\r\n")) else "\n"
        rep_norm = replacement.replace("\r\n", "\n")
        if rep_norm.endswith("\n"):
            rep_final = rep_norm[:-1].replace("\n", eol) + eol
        else:
            rep_final = rep_norm.replace("\n", eol) + (eol if c_lines[idx + n_t - 1].endswith(("\n", "\r\n")) else "")
        new_content = "".join(c_lines[:idx]) + rep_final + "".join(c_lines[idx + n_t :])
        return new_content, 1
    return None, 0


def _has_webkit2_offscreen() -> bool:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    try:
        import gi  # type: ignore
        gi.require_version("Gdk", "3.0")
        gi.require_version("Gtk", "3.0")
        gi.require_version("WebKit2", "4.1")
        return True
    except Exception:
        return False


def find_headless_browser() -> str | None:
    if _has_webkit2_offscreen():
        return "webkit2gtk-ephemeral"
    for cand in ("firefox", "chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "brave-browser"):
        p = shutil.which(cand)
        if p:
            return p
    return None


def _validate_web_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if not url:
        raise ValueError("URL is required.")
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
        url = "https://" + url
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme '{parsed.scheme}://' — only http:// and https:// are allowed.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("URL is missing a hostname.")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    # Protect Krater Engine (8085), Krater Studio CSRF UI (8090), and OpenCode Server (4096)
    if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0") and port in BLOCKED_LOOPBACK_PORTS:
        raise ValueError(f"Access to internal Krater service port :{port} is blocked for security.")

    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve host '{host}': {exc}") from exc

    for info in infos:
        ip_str = info[4][0].split("%")[0]
        ip_obj = ipaddress.ip_address(ip_str)
        if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
            raise ValueError(f"Blocked restricted address ({ip_str}) for host '{host}'.")
        if ip_obj.is_loopback and port in BLOCKED_LOOPBACK_PORTS:
            raise ValueError(f"Access to internal Krater service port :{port} is blocked for security.")
    return urllib.parse.urlunparse(parsed)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        _validate_web_url(resolved)
        return super().redirect_request(req, fp, code, msg, headers, resolved)


class _ReadableMarkdownParser(html.parser.HTMLParser):
    """Zero-dependency HTML -> clean Markdown extractor tailored for technical docs & code pages."""

    SKIP_TAGS = {"script", "style", "svg", "noscript", "template", "iframe", "canvas"}
    BLOCK_TAGS = {"p", "div", "section", "article", "main", "header", "footer", "aside", "blockquote", "tr", "ul", "ol", "dl", "dt", "dd", "hr"}

    def __init__(self, base_url: str = ""):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.skip_depth = 0
        self.in_title = False
        self.in_pre = 0
        self.in_code = 0
        self.link_href = ""
        self.link_buf: list[str] = []
        self.title = ""
        self.meta_desc = ""
        self.out: list[str] = []

    def _emit(self, s: str):
        if self.link_href:
            self.link_buf.append(s)
        else:
            self.out.append(s)

    def handle_starttag(self, tag: str, attrs):
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t in self.SKIP_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if t == "title":
            self.in_title = True
        elif t == "meta":
            name = (attr_map.get("name") or attr_map.get("property") or "").lower()
            if name in ("description", "og:description") and not self.meta_desc:
                self.meta_desc = attr_map.get("content", "").strip()
        elif t in ("h1", "h2", "h3", "h4"):
            lvl = int(t[1])
            self._emit(f"\n\n{'#' * lvl} ")
        elif t == "br":
            self._emit("\n")
        elif t == "hr":
            self._emit("\n\n---\n\n")
        elif t == "li":
            self._emit("\n- ")
        elif t == "pre":
            self.in_pre += 1
            self._emit("\n\n```\n")
        elif t == "code":
            self.in_code += 1
            if not self.in_pre:
                self._emit("`")
        elif t in ("th", "td"):
            self._emit(" | ")
        elif t in self.BLOCK_TAGS:
            self._emit("\n\n")
        elif t == "a":
            href = attr_map.get("href", "").strip()
            if href and not href.startswith(("#", "javascript:", "mailto:")):
                self.link_href = urllib.parse.urljoin(self.base_url, href) if self.base_url else href
                self.link_buf = []

    def handle_endtag(self, tag: str):
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth:
            return
        if t == "title":
            self.in_title = False
        elif t in ("h1", "h2", "h3", "h4"):
            self._emit("\n\n")
        elif t == "pre":
            self.in_pre = max(0, self.in_pre - 1)
            self._emit("\n```\n\n")
        elif t == "code":
            if not self.in_pre and self.in_code > 0:
                self._emit("`")
            self.in_code = max(0, self.in_code - 1)
        elif t == "a" and self.link_href:
            label = re.sub(r"\s+", " ", "".join(self.link_buf)).strip()
            href = self.link_href
            self.link_href = ""
            self.link_buf = []
            if label:
                self.out.append(f"[{label}]({href})")
        elif t in self.BLOCK_TAGS:
            self._emit("\n")

    def handle_data(self, data: str):
        if self.skip_depth or not data:
            return
        if self.in_title:
            self.title += data
            return
        if self.in_pre:
            self._emit(data)
        else:
            cleaned = re.sub(r"[ \t\r\f\v]+", " ", data.replace("\n", " "))
            if cleaned:
                self._emit(cleaned)

    def get_markdown(self) -> tuple[str, str]:
        title = re.sub(r"\s+", " ", self.title).strip()
        raw = "".join(self.out)
        # Preserve indentation inside fenced code blocks
        rebuilt: list[str] = []
        in_fence = False
        raw_lines = raw.splitlines()
        for rln in raw_lines:
            if rln.strip().startswith("```"):
                in_fence = not in_fence
                rebuilt.append("```")
            elif in_fence:
                rebuilt.append(rln.rstrip())
            else:
                s = re.sub(r" {2,}", " ", rln).strip()
                s = re.sub(r"^(\|\s*)+", "| ", s)
                rebuilt.append(s)
        text = "\n".join(rebuilt)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if self.meta_desc and self.meta_desc not in text[:600]:
            text = f"> {self.meta_desc}\n\n{text}".strip()
        return title, text


def _html_to_markdown(html_text: str, base_url: str = "") -> tuple[str, str]:
    parser = _ReadableMarkdownParser(base_url=base_url)
    parser.feed(html_text)
    parser.close()
    return parser.get_markdown()


_WEBKIT_SNAPSHOT_SCRIPT = r"""
import base64, io, ipaddress, json, re, socket, sys, urllib.parse, gi
gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import GLib, Gtk, WebKit2

target_url = sys.argv[1]
want_shot = sys.argv[2] == "1"
BLOCKED_PORTS = {8085, 8090, 4096}

def allow_uri(raw):
    p = urllib.parse.urlparse(raw or "")
    if p.scheme in ("about", "data", "blob"):
        return True
    if p.scheme not in ("http", "https"):
        return False
    h = (p.hostname or "").strip().lower()
    if not h:
        return False
    port = p.port or (443 if p.scheme == "https" else 80)
    if h in ("localhost", "127.0.0.1", "::1", "0.0.0.0") and port in BLOCKED_PORTS:
        return False
    try:
        for info in socket.getaddrinfo(h, port, proto=socket.IPPROTO_TCP):
            ip_obj = ipaddress.ip_address(info[4][0].split("%")[0])
            if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
                return False
            if ip_obj.is_loopback and port in BLOCKED_PORTS:
                return False
    except Exception:
        return False
    return True

ctx = WebKit2.WebContext.new_ephemeral()
wv = WebKit2.WebView.new_with_context(ctx)
st = wv.get_settings()
st.set_enable_media(False)
st.set_enable_webaudio(False)
win = Gtk.OffscreenWindow()
win.set_default_size(1280, 860)
wv.set_size_request(1280, 860)
win.add(wv)
win.show_all()

result = {"ok": False, "html": "", "png_b64": "", "error": ""}
done = False
captured = False

def finish():
    global done
    if not done:
        done = True
        Gtk.main_quit()
    return False

def on_policy(view, decision, dtype):
    if dtype in (WebKit2.PolicyDecisionType.NAVIGATION_ACTION, WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION):
        uri = decision.get_navigation_action().get_request().get_uri()
        if not allow_uri(uri):
            result["error"] = f"Blocked restricted navigation target: {uri}"
            decision.ignore()
            GLib.idle_add(finish)
            return True
    return False

def on_snap(view, res):
    try:
        surf = view.get_snapshot_finish(res)
        buf = io.BytesIO()
        surf.write_to_png(buf)
        result["png_b64"] = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as exc:
        result["snap_error"] = str(exc)
    finish()

def on_js(view, res):
    try:
        val = view.evaluate_javascript_finish(res)
        result["html"] = val.to_string() if val else ""
        result["ok"] = True
    except Exception as exc:
        result["error"] = str(exc)
    if want_shot:
        view.get_snapshot(WebKit2.SnapshotRegion.VISIBLE, WebKit2.SnapshotOptions.NONE, None, on_snap)
    else:
        finish()

def capture_dom():
    global captured
    if captured or done:
        return False
    captured = True
    wv.evaluate_javascript("document.documentElement ? document.documentElement.outerHTML : ''", -1, None, None, None, on_js)
    return False

def on_load(view, event):
    if event == WebKit2.LoadEvent.FINISHED:
        GLib.timeout_add(550, capture_dom)

def on_fail(view, event, failing_uri, err):
    if not result["error"]:
        result["error"] = str(err)
    GLib.timeout_add(50, finish)
    return True

wv.connect("decide-policy", on_policy)
wv.connect("load-changed", on_load)
wv.connect("load-failed", on_fail)
GLib.timeout_add_seconds(14, capture_dom)
GLib.timeout_add_seconds(17, finish)
wv.load_uri(target_url)
Gtk.main()
sys.stdout.write(json.dumps(result))
"""


def _run_ephemeral_browser(url: str, capture_screenshot: bool = False) -> dict:
    """Render a URL in an in-memory ephemeral WebKit2GTK context (or disposable headless Firefox/Chromium profile)."""
    if _has_webkit2_offscreen():
        proc = subprocess.Popen(
            [sys.executable, "-c", _WEBKIT_SNAPSHOT_SCRIPT, url, "1" if capture_screenshot else "0"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            out, err = proc.communicate(timeout=20)
            if out and out.strip().startswith("{"):
                data = json.loads(out.strip().splitlines()[-1])
                dom_html = data.get("html") or ""
                png_b64 = data.get("png_b64") or ""
                img_data_url = f"data:image/png;base64,{png_b64}" if png_b64 else ""
                if data.get("ok") or dom_html.strip() or img_data_url:
                    title, md = _html_to_markdown(dom_html, base_url=url) if dom_html.strip() else ("", "")
                    return {"ok": True, "title": title, "markdown": md, "image_data_url": img_data_url}
                if data.get("error") and "Blocked restricted" in data["error"]:
                    return {"ok": False, "error": data["error"]}
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            proc.communicate()
        except Exception:
            pass

    browser = None
    for cand in ("firefox", "chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "brave-browser"):
        p = shutil.which(cand)
        if p:
            browser = p
            break
    if not browser:
        return {"ok": False, "error": "No local WebKit2GTK, Firefox, or Chromium renderer available."}

    with tempfile.TemporaryDirectory(prefix="krater-web-") as tmp_dir:
        profile_dir = Path(tmp_dir) / "profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        shot_path = Path(tmp_dir) / "page.png"
        bname = Path(browser).name.lower()

        def _exec(cmd_args: list[str], timeout_s: int = 18) -> tuple[int, str, str]:
            proc = subprocess.Popen(
                cmd_args,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            try:
                out, err = proc.communicate(timeout=timeout_s)
                return proc.returncode, out or "", err or ""
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
                proc.communicate()
                return -1, "", f"Headless browser timed out after {timeout_s}s"

        if "firefox" in bname:
            img_data_url = ""
            if capture_screenshot:
                _exec([browser, "--headless", "--profile", str(profile_dir), f"--screenshot={shot_path}", "--window-size=1280,860", url], timeout_s=18)
                if shot_path.is_file() and shot_path.stat().st_size > 0:
                    b64 = base64.b64encode(shot_path.read_bytes()).decode("ascii")
                    img_data_url = f"data:image/png;base64,{b64}"
            # Fetch HTML cleanly via safe redirect opener alongside Firefox screenshot
            dom_html = ""
            try:
                opener = urllib.request.build_opener(_SafeRedirectHandler)
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) KraterStudio/1.0"})
                with opener.open(req, timeout=12) as resp:
                    _validate_web_url(resp.geturl())
                    dom_html = resp.read(MAX_WEB_RAW_BYTES).decode("utf-8", errors="replace")
            except Exception:
                pass
            if not dom_html.strip() and not img_data_url:
                return {"ok": False, "error": "Firefox headless screenshot failed."}
            title, md = _html_to_markdown(dom_html, base_url=url) if dom_html.strip() else ("", "")
            return {"ok": True, "title": title, "markdown": md, "image_data_url": img_data_url}

        common_flags = [
            browser,
            "--headless=new",
            f"--user-data-dir={profile_dir}",
            "--incognito",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-sync",
            "--disable-background-networking",
            "--disable-gpu",
            "--hide-scrollbars",
            "--mute-audio",
            "--window-size=1280,860",
        ]
        img_data_url = ""
        if capture_screenshot:
            _exec([*common_flags, f"--screenshot={shot_path}", url], timeout_s=18)
            if shot_path.is_file() and shot_path.stat().st_size > 0:
                b64 = base64.b64encode(shot_path.read_bytes()).decode("ascii")
                img_data_url = f"data:image/png;base64,{b64}"
        rc, dom_html, err = _exec([*common_flags, "--dump-dom", url], timeout_s=16)
        if not dom_html.strip() and not img_data_url:
            return {"ok": False, "error": err.strip() or f"Headless render failed (exit {rc})"}
        title, md = _html_to_markdown(dom_html, base_url=url) if dom_html.strip() else ("", "")
        return {"ok": True, "title": title, "markdown": md, "image_data_url": img_data_url}


def fetch_reference_url(raw_url: str, render_js: bool = False, capture_screenshot: bool = False) -> dict:
    """Shared URL reader & visual inspector used by both Agent tools and /web or /snap chat attachments."""
    try:
        safe_url = _validate_web_url(raw_url)
    except ValueError as exc:
        return {"ok": False, "summary": "Blocked URL", "output": f"Error: {exc}", "error": str(exc)}

    parsed = urllib.parse.urlparse(safe_url)
    short_host = (parsed.netloc + parsed.path).rstrip("/")[:52] or safe_url[:52]

    if capture_screenshot:
        res = _run_ephemeral_browser(safe_url, capture_screenshot=True)
        if not res.get("ok"):
            return {"ok": False, "summary": f"inspect_webpage failed ({short_host})", "output": f"Error: {res.get('error')}", "error": res.get("error")}
        title = res.get("title") or short_host
        md = (res.get("markdown") or "").strip()
        truncated = len(md) > MAX_WEB_CHARS
        if truncated:
            md = md[:MAX_WEB_CHARS] + f"\n\n... [page text truncated at {MAX_WEB_CHARS} chars]"
        header = f"URL: {safe_url}\nTitle: {title}\nVisual Screenshot: Attached (1280x860 PNG)\n\n"
        return {
            "ok": True,
            "url": safe_url,
            "title": title,
            "summary": f"Inspected {short_host} (screenshot + {len(md)} chars)",
            "output": header + (md or "(No visible DOM text extracted — inspect visual screenshot)"),
            "text": header + (md or ""),
            "chars": len(md),
            "image_data_url": res.get("image_data_url") or "",
        }

    if render_js:
        res = _run_ephemeral_browser(safe_url, capture_screenshot=False)
        if res.get("ok") and res.get("markdown"):
            title = res.get("title") or short_host
            md = res["markdown"]
            if len(md) > MAX_WEB_CHARS:
                md = md[:MAX_WEB_CHARS] + f"\n\n... [truncated at {MAX_WEB_CHARS} chars]"
            out = f"URL: {safe_url}\nTitle: {title}\n\n{md}"
            return {"ok": True, "url": safe_url, "title": title, "summary": f"Fetched {short_host} (JS DOM, {len(md)} chars)", "output": out, "text": out, "chars": len(out)}

    opener = urllib.request.build_opener(_SafeRedirectHandler)
    req = urllib.request.Request(
        safe_url,
        headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) KraterStudio/1.0",
            "Accept": "text/html,application/xhtml+xml,text/markdown,text/plain,application/json;q=0.9,*/*;q=0.5",
        },
    )
    try:
        with opener.open(req, timeout=14) as resp:
            final_url = resp.geturl()
            _validate_web_url(final_url)
            ctype = (resp.headers.get("Content-Type") or "").lower()
            raw = resp.read(MAX_WEB_RAW_BYTES + 1)
    except Exception as exc:
        # Fallback to headless browser if a site blocks plain urllib or requires browser TLS/JS
        if find_headless_browser():
            res = _run_ephemeral_browser(safe_url, capture_screenshot=False)
            if res.get("ok") and res.get("markdown"):
                title = res.get("title") or short_host
                md = res["markdown"][:MAX_WEB_CHARS]
                out = f"URL: {safe_url}\nTitle: {title}\n\n{md}"
                return {"ok": True, "url": safe_url, "title": title, "summary": f"Fetched {short_host} ({len(md)} chars)", "output": out, "text": out, "chars": len(out)}
        return {"ok": False, "summary": f"fetch_webpage failed ({short_host})", "output": f"Error fetching {safe_url}: {exc}", "error": str(exc)}

    if b"\x00" in raw[:2048] and "html" not in ctype and "json" not in ctype and "text" not in ctype:
        return {
            "ok": False,
            "summary": f"Skipped binary URL ({short_host})",
            "output": f"Error: URL returned non-text binary content ({ctype or 'binary'}).",
            "error": f"URL returned binary content ({ctype or 'binary'})",
        }

    decoded = raw[:MAX_WEB_RAW_BYTES].decode("utf-8", errors="replace")
    title = short_host
    if "json" in ctype:
        try:
            pretty = json.dumps(json.loads(decoded), indent=2, ensure_ascii=False)
            body_txt = f"```json\n{pretty}\n```"
        except Exception:
            body_txt = decoded
    elif "html" in ctype or "<html" in decoded[:1000].lower() or "<!doctype html" in decoded[:1000].lower():
        title, body_txt = _html_to_markdown(decoded, base_url=final_url)
        # Auto-fallback to headless browser DOM dump if static HTML is an empty client-rendered SPA shell
        if len(body_txt.strip()) < 220 and find_headless_browser():
            res = _run_ephemeral_browser(final_url, capture_screenshot=False)
            if res.get("ok") and len((res.get("markdown") or "").strip()) > len(body_txt.strip()):
                title = res.get("title") or title
                body_txt = res["markdown"]
    else:
        body_txt = decoded.strip()

    title = title or short_host
    if len(body_txt) > MAX_WEB_CHARS:
        body_txt = body_txt[:MAX_WEB_CHARS] + f"\n\n... [truncated at {MAX_WEB_CHARS} chars]"
    out = f"URL: {final_url}\nTitle: {title}\n\n{body_txt}"
    return {
        "ok": True,
        "url": final_url,
        "title": title,
        "summary": f"Read {short_host} ({len(body_txt)} chars)",
        "output": out,
        "text": out,
        "chars": len(out),
    }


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


def execute_tool(workspace_str: str, name: str, args: dict, searx_url: str = "", sandbox: bool = True, web_access: bool = False) -> dict:
    if name == "web_search":
        if not searx_url:
            return {"ok": False, "summary": "web_search disabled", "output": "Error: Local SearXNG web search is disabled."}
        return execute_web_search(searx_url, str(args.get("query", "")))
    if name in ("fetch_webpage", "inspect_webpage"):
        if not web_access:
            return {
                "ok": False,
                "summary": f"{name} blocked (Web: Off)",
                "output": "Error: External Web Access is currently Off (Air-Gapped). Enable 'Web: On' in Params or Hardware & Tools.",
            }
        return fetch_reference_url(
            str(args.get("url", "")),
            render_js=bool(args.get("render_js", False)),
            capture_screenshot=(name == "inspect_webpage"),
        )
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
            actual_end = min(end, total)
            more_hint = f" — {total - actual_end} more lines below (next start_line={actual_end + 1})" if actual_end < total else ""
            header = f"File: {fp.relative_to(ws)} (lines {start}-{actual_end} of {total}{more_hint})\n"
            return {"ok": True, "summary": f"Read {fp.relative_to(ws)} ({start}-{actual_end}/{total})", "output": header + out}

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
                    "file": rel_label,
                    "added": added,
                    "removed": removed,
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
                "file": rel_label,
                "added": nlines,
                "removed": 0,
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
            new, count = _smart_replace_text(old, target, replacement, first_only=False)
            if new is None or count == 0:
                return {"ok": False, "summary": f"edit_file {rel_label} (target not found)", "output": "Error: target string not found in file. Read the target lines first to verify exact indentation and lines."}
            fp.write_text(new, encoding="utf-8")
            diff_txt, added, removed = _make_diff(old, new, rel_label)
            backup = {"path": rel_label, "existed": True, "old_content": old if len(old) <= 250000 else None}
            return {
                "ok": True,
                "summary": f"Edited {rel_label} (+{added} -{removed})",
                "output": f"Applied {count} replacement(s) in {rel_label} (+{added} -{removed} lines).",
                "diff": diff_txt,
                "file": rel_label,
                "added": added,
                "removed": removed,
                "backup": backup,
            }

        if name == "multi_edit_file":
            rel = str(args.get("path", ""))
            edits = args.get("edits") or []
            fp = _resolve_in_workspace(ws, rel)
            if not fp.is_file():
                return {"ok": False, "summary": f"multi_edit_file {rel} (missing)", "output": f"File not found: {rel}"}
            if not isinstance(edits, list) or not edits:
                return {"ok": False, "summary": f"multi_edit_file {rel} (empty edits)", "output": "Error: edits array is required."}
            rel_label = str(fp.relative_to(ws))
            old = fp.read_text(encoding="utf-8")
            cur = old
            for idx, item in enumerate(edits, 1):
                t = str((item or {}).get("target", ""))
                r = str((item or {}).get("replacement", ""))
                nxt, cnt = _smart_replace_text(cur, t, r, first_only=True)
                if nxt is None or cnt == 0:
                    return {
                        "ok": False,
                        "summary": f"multi_edit_file {rel_label} (edit #{idx} not found)",
                        "output": f"Error: edit #{idx} target string not found in {rel_label}. No changes were written.",
                    }
                cur = nxt
            fp.write_text(cur, encoding="utf-8")
            diff_txt, added, removed = _make_diff(old, cur, rel_label)
            backup = {"path": rel_label, "existed": True, "old_content": old if len(old) <= 250000 else None}
            return {
                "ok": True,
                "summary": f"Multi-edited {rel_label} ({len(edits)} edits, +{added} -{removed})",
                "output": f"Applied {len(edits)} atomic edits in {rel_label} (+{added} -{removed} lines).",
                "diff": diff_txt,
                "file": rel_label,
                "added": added,
                "removed": removed,
                "backup": backup,
            }

        if name == "update_plan":
            raw_steps = args.get("steps") or []
            clean_steps = []
            for s in raw_steps[:12]:
                if isinstance(s, dict) and s.get("title"):
                    st = str(s.get("status", "pending")).lower()
                    if st not in ("pending", "in_progress", "done", "failed"):
                        st = "pending"
                    clean_steps.append({"title": str(s["title"]).strip()[:90], "status": st})
            done_n = sum(1 for s in clean_steps if s["status"] == "done")
            return {
                "ok": True,
                "summary": f"Updated plan ({done_n}/{len(clean_steps)} done)",
                "output": "\n".join(f"[{s['status']}] {s['title']}" for s in clean_steps) or "Plan cleared.",
                "plan": clean_steps,
            }

        if name == "git_status":
            proc = subprocess.run(["git", "status", "--short", "--branch"], cwd=str(ws), capture_output=True, text=True, timeout=10)
            out = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
            if proc.returncode != 0:
                return {"ok": False, "summary": "git_status (not a git repo)", "output": out or "Not a git repository."}
            lines = out.splitlines()
            branch = lines[0].replace("## ", "").strip() if lines else "git"
            dirty = max(0, len(lines) - 1)
            return {"ok": True, "summary": f"Git status ({branch}, {dirty} changed)", "output": out}

        if name == "git_diff":
            rel = str(args.get("path", "") or "").strip()
            staged = bool(args.get("staged", False))
            cmd = ["git", "diff"]
            if staged:
                cmd.append("--cached")
            if rel:
                target_p = _resolve_in_workspace(ws, rel)
                cmd += ["--", str(target_p.relative_to(ws))]
            proc = subprocess.run(cmd, cwd=str(ws), capture_output=True, text=True, timeout=15)
            out = (proc.stdout or "").strip()
            if proc.returncode != 0:
                return {"ok": False, "summary": "git_diff failed", "output": (proc.stderr or "git diff failed").strip()}
            shown = out[:MAX_READ_CHARS] + ("\n... (diff truncated)" if len(out) > MAX_READ_CHARS else "")
            return {
                "ok": True,
                "summary": f"Git diff{' ' + rel if rel else ''} ({len(out.splitlines())} lines)",
                "output": shown or "(no diff)",
                "diff": "\n".join(out.splitlines()[:80]) if out else "",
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


def list_workspace_files_flat(workspace_str: str, limit: int = 800) -> list[str]:
    if not workspace_str or not workspace_str.strip():
        return []
    ws = Path(os.path.expanduser(workspace_str.strip())).resolve()
    if not ws.is_dir():
        return []
    files = []
    for dp, dns, fns in os.walk(ws):
        dns[:] = sorted(x for x in dns if x not in SKIP_DIRS and not x.startswith("."))
        for fn in sorted(fns):
            if fn.startswith(".") and fn not in (".gitignore", ".env.example"):
                continue
            files.append(str((Path(dp) / fn).relative_to(ws)))
            if len(files) >= limit:
                return files
    return files


def read_workspace_git_summary(workspace_str: str) -> dict:
    if not workspace_str or not workspace_str.strip():
        return {"is_git": False}
    ws = Path(os.path.expanduser(workspace_str.strip())).resolve()
    if not ws.is_dir():
        return {"is_git": False}
    try:
        p = subprocess.run(["git", "status", "--porcelain", "--branch"], cwd=str(ws), capture_output=True, text=True, timeout=5)
        if p.returncode != 0:
            return {"is_git": False}
        lines = (p.stdout or "").splitlines()
        head = lines[0].replace("## ", "").split("...")[0].strip() if lines else "HEAD"
        dirty = max(0, len(lines) - 1)
        d = subprocess.run(["git", "diff", "HEAD"], cwd=str(ws), capture_output=True, text=True, timeout=8)
        diff_txt = (d.stdout or "").strip()
        if not diff_txt and dirty > 0:
            d2 = subprocess.run(["git", "diff"], cwd=str(ws), capture_output=True, text=True, timeout=8)
            diff_txt = (d2.stdout or "").strip()
        return {
            "is_git": True,
            "branch": head,
            "dirty": dirty,
            "status": "\n".join(lines[1:60]),
            "diff": diff_txt[:64000],
        }
    except Exception:
        return {"is_git": False}
