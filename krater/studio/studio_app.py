#!/usr/bin/env python3
"""Krater Studio (Obsidian Cockpit) — Optional standalone local desktop chatbox,
Native Local Coding Agent, OpenCode hub, and live AMD GPU hardware status bar for Krater on Linux.
Serves strictly on 127.0.0.1:8090 with per-boot CSRF token protection and zero external dependencies.
"""
import base64
import glob
import http.client
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from agent_tools import (
    BWRAP_BIN,
    TOOL_SCHEMAS,
    WEB_SEARCH_SCHEMA,
    WEB_TOOLS_SCHEMAS,
    _is_binary_file,
    _resolve_in_workspace,
    execute_tool,
    fetch_reference_url,
    find_headless_browser,
    list_workspace_files_flat,
    read_workspace_git_summary,
    revert_backups,
)

HOST = "127.0.0.1"
PORT = int(os.environ.get("KRATER_STUDIO_PORT", "8090"))
KRATER_HOST = "127.0.0.1"
KRATER_PORT = int(os.environ.get("KRATER_PORT", "8085"))
KRATER_CFG_DIR = Path.home() / ".config/krater"
OPENCODE_ENV = KRATER_CFG_DIR / "opencode.env"
CHATS_FILE = KRATER_CFG_DIR / "chats.json"
CHATS_LOCK = threading.Lock()
CSRF_TOKEN = secrets.token_urlsafe(24)
MAX_CHAT_BODY_BYTES = 48 * 1024 * 1024  # 48 MiB cap for multimodal base64 image requests & disk chat sync
MAX_AGENTS_MD_CHARS = 16000
MAX_DOC_CHARS = 120000
ALLOWED_ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}

MODEL_PACK_CATALOG = [
    {"id": "qwen4", "name": "Qwen4-35B-A3B NVFP4", "size": "~35 GB", "raw_file": "Qwen4-35B-A3B-NVFP4.basalt", "spliced_file": "Qwen4-35B-A3B-NVFP4-krater.basalt", "presets": ["qwen4-128k", "qwen4-256k", "qwen4-128k-busy"], "note": "Fastest all-rounder (360–738 tok/s) + DFlash 2"},
    {"id": "qwen4-uncensored", "name": "Qwen4-35B-A3B Heretic v3", "size": "~45 GB", "raw_file": "Qwen4-35B-A3B-Uncensored-Heretic-v3-NVFP4.basalt", "spliced_file": "Qwen4-35B-A3B-Uncensored-Heretic-v3-NVFP4-krater.basalt", "presets": ["qwen4-uncensored-128k", "qwen4-uncensored-256k"], "note": "Uncensored Qwen4 + DFlash 2 (~90 GB peak during splice)"},
    {"id": "glimmer", "name": "Muse Glimmer 1.5 30B", "size": "~20 GB", "raw_file": "", "spliced_file": "", "presets": ["glimmer-128k", "glimmer-256k"], "note": "Compact 20 GB uncensored NVFP4 pack"},
    {"id": "mistral", "name": "Mistral 5 Nano 95B-A7B", "size": "~60 GB", "raw_file": "", "spliced_file": "", "presets": ["mistral5-nano-128k", "mistral5-nano-256k"], "note": "Large 95B MoE MXFP4 + EAGLE-3 drafter"},
]


def read_engine_status() -> dict:
    try:
        with urllib.request.urlopen(f"http://{KRATER_HOST}:{KRATER_PORT}/v1/status", timeout=1.2) as r:
            d = json.loads(r.read().decode("utf-8"))
        return {
            "engine_loaded": bool(d.get("loaded")),
            "engine_loading": bool(d.get("loading")),
            "engine_model": str(d.get("model") or ""),
        }
    except Exception:
        return {"engine_loaded": False, "engine_loading": False, "engine_model": ""}


def get_model_packs_status() -> list:
    repo_root = HERE.parent.parent
    cfg_path = repo_root / "krater/config.json"
    models_dir = repo_root / "models"
    configured_presets = set()
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            models_cfg = cfg.get("models")
            if isinstance(models_cfg, dict):
                configured_presets.update(models_cfg.keys())
            elif isinstance(models_cfg, list):
                for entry in models_cfg:
                    if isinstance(entry, dict):
                        for k in ("alias", "name", "id"):
                            if entry.get(k):
                                configured_presets.add(str(entry[k]))
        except Exception:
            pass
    out = []
    for item in MODEL_PACK_CATALOG:
        installed = any(p in configured_presets for p in item["presets"])
        reclaim_gb = 0.0
        if item["raw_file"] and item["spliced_file"]:
            raw_p = models_dir / item["raw_file"]
            spl_p = models_dir / item["spliced_file"]
            if raw_p.is_file() and spl_p.is_file():
                reclaim_gb = round(raw_p.stat().st_size / (1024**3), 1)
        out.append({**item, "installed": installed, "reclaim_gb": reclaim_gb})
    return out


def extract_document_text(filename: str, raw_bytes: bytes) -> dict:
    ext = Path(filename or "").suffix.lower()
    if ext == ".pdf":
        pdftotext = shutil.which("pdftotext")
        if not pdftotext:
            return {"ok": False, "error": "pdftotext not found. Install poppler-utils: sudo apt install poppler-utils"}
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            tf.write(raw_bytes)
            tmp_pdf = tf.name
        try:
            proc = subprocess.run(
                [pdftotext, "-layout", tmp_pdf, "-"],
                capture_output=True,
                timeout=30,
            )
            if proc.returncode != 0:
                err = proc.stderr.decode("utf-8", errors="replace").strip()
                return {"ok": False, "error": f"PDF extraction failed: {err or 'unreadable PDF'}"}
            text = proc.stdout.decode("utf-8", errors="replace").strip()
        finally:
            try:
                os.unlink(tmp_pdf)
            except OSError:
                pass
    else:
        if b"\x00" in raw_bytes[:4096]:
            return {"ok": False, "error": "Binary file is not supported as a text document."}
        text = raw_bytes.decode("utf-8", errors="replace").strip()

    if not text:
        return {"ok": False, "error": "No readable text found in document (scanned PDFs can be pasted as screenshots instead)."}
    truncated = len(text) > MAX_DOC_CHARS
    if truncated:
        text = text[:MAX_DOC_CHARS] + f"\n\n... [document truncated at {MAX_DOC_CHARS} chars]"
    return {"ok": True, "filename": Path(filename).name, "text": text, "chars": len(text), "truncated": truncated}


def read_workspace_agents_md(workspace_str: str) -> dict:
    if not workspace_str or not workspace_str.strip():
        return {"found": False, "filename": "", "content": ""}
    try:
        ws = Path(os.path.expanduser(workspace_str.strip())).resolve()
        if not ws.is_dir():
            return {"found": False, "filename": "", "content": ""}
        for name in ("AGENTS.md", "agents.md"):
            cand = (ws / name).resolve()
            if cand.parent == ws and cand.is_file():
                raw = cand.read_text(encoding="utf-8", errors="replace")
                truncated = len(raw) > MAX_AGENTS_MD_CHARS
                content = raw[:MAX_AGENTS_MD_CHARS] + ("\n... [AGENTS.md truncated at 16K chars]" if truncated else "")
                return {"found": True, "filename": name, "content": content, "chars": len(raw)}
    except Exception:
        pass
    return {"found": False, "filename": "", "content": ""}


def load_saved_chats() -> list:
    with CHATS_LOCK:
        if not CHATS_FILE.exists():
            return []
        try:
            data = json.loads(CHATS_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []


def save_chats_to_disk(chats: list) -> None:
    if not isinstance(chats, list):
        raise ValueError("chats must be a list")
    with CHATS_LOCK:
        KRATER_CFG_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(KRATER_CFG_DIR, 0o700)
        except OSError:
            pass
        fd, tmp_path = tempfile.mkstemp(dir=str(KRATER_CFG_DIR), prefix=".chats-", suffix=".tmp")
        try:
            os.chmod(tmp_path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(chats[:60], f, ensure_ascii=False)
            os.replace(tmp_path, CHATS_FILE)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise


def read_gpu_stats():
    vram_used = vram_total = 0
    temp_c = None
    junction_c = None
    power_w = None
    sclk_mhz = None
    gpu_busy = None
    profile = "unknown"

    best_dev = None
    best_total = 0
    for used_p in sorted(glob.glob("/sys/class/drm/card*/device/mem_info_vram_used")):
        dev = Path(used_p).parent
        try:
            total = int((dev / "mem_info_vram_total").read_text().strip())
            if total > best_total and total > 2 * 1024**3:
                best_total = total
                best_dev = dev
        except OSError:
            continue

    if best_dev is not None:
        try:
            vram_total = best_total
            vram_used = int((best_dev / "mem_info_vram_used").read_text().strip())
        except OSError:
            pass
        busy_f = best_dev / "gpu_busy_percent"
        if busy_f.exists():
            try:
                gpu_busy = int(busy_f.read_text().strip())
            except (OSError, ValueError):
                pass
        for hw in sorted(glob.glob(str(best_dev / "hwmon/hwmon*"))):
            hwp = Path(hw)
            t1 = hwp / "temp1_input"
            if t1.exists():
                try:
                    temp_c = round(int(t1.read_text().strip()) / 1000.0, 1)
                except (OSError, ValueError):
                    pass
            t2 = hwp / "temp2_input"
            if t2.exists():
                try:
                    junction_c = round(int(t2.read_text().strip()) / 1000.0, 1)
                except (OSError, ValueError):
                    pass
            for pf_name in ("power1_average", "power1_input"):
                pf = hwp / pf_name
                if pf.exists():
                    try:
                        power_w = round(int(pf.read_text().strip()) / 1_000_000.0, 0)
                        break
                    except (OSError, ValueError):
                        pass
            f1 = hwp / "freq1_input"
            if f1.exists():
                try:
                    sclk_mhz = round(int(f1.read_text().strip()) / 1_000_000.0)
                except (OSError, ValueError):
                    pass
            break
        prof_file = best_dev / "pp_power_profile_mode"
        if prof_file.exists():
            try:
                for line in prof_file.read_text().splitlines():
                    if "*" in line:
                        profile = line.split(":")[0].strip().split()[-1].rstrip("*")
                        break
            except OSError:
                pass

    gov = "unknown"
    try:
        gov = Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor").read_text().strip()
    except OSError:
        pass
    return {
        "vram_used_gib": round(vram_used / (1024**3), 2),
        "vram_total_gib": round(vram_total / (1024**3), 2),
        "temp_c": temp_c,
        "junction_c": junction_c,
        "power_w": int(power_w) if power_w is not None else None,
        "sclk_mhz": sclk_mhz,
        "gpu_busy_pct": gpu_busy,
        "gpu_profile": profile,
        "cpu_governor": gov,
    }


def service_active(unit: str) -> bool:
    r = subprocess.run(
        ["systemctl", "--user", "is-active", "--quiet", unit],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return r.returncode == 0


def read_opencode_password() -> str:
    if OPENCODE_ENV.exists():
        for line in OPENCODE_ENV.read_text().splitlines():
            if line.startswith("OPENCODE_SERVER_PASSWORD="):
                return line.split("=", 1)[1].strip()
    return ""


ICON_SVG = (HERE / "icon.svg").read_text(encoding="utf-8")

HTML_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Krater Studio</title>
<link rel="icon" type="image/svg+xml" href="/icon.svg">
<style>
:root {
  --bg: #0a0c12; --rail: #080a0f; --side: #0d1017; --bar: #0e1119; --foot: #0b0e15;
  --panel: #121621; --card: #10141e; --border: #19202e; --border2: #242e42;
  --text: #e5e7eb; --muted: #94a3b8; --dim: #64748b;
  --accent: #6366f1; --accent2: #818cf8; --accent-soft: rgba(99,102,241,.18);
  --ok: #34d399; --err: #f87171;
  --user-bg: #182032; --user-bd: #25304a; --code-bg: #080b10;
}
*{box-sizing:border-box;margin:0;padding:0;font-family:-apple-system,BlinkMacSystemFont,'Inter','Segoe UI',sans-serif}
*::-webkit-scrollbar{width:6px;height:6px}
*::-webkit-scrollbar-track{background:transparent}
*::-webkit-scrollbar-thumb{background:#1f273a;border-radius:999px}
*::-webkit-scrollbar-thumb:hover{background:#313d59}
body{background:var(--bg);color:var(--text);height:100vh;display:flex;flex-direction:column;overflow:hidden;user-select:none;-webkit-user-select:none;-webkit-font-smoothing:antialiased}
.wrap{flex:1;display:flex;min-height:0}

/* Slim Left Icon Rail */
.rail{width:56px;background:var(--rail);border-right:1px solid var(--border);display:flex;flex-direction:column;align-items:center;padding:12px 0;gap:10px;flex-shrink:0}
.rlogo{width:36px;height:36px;margin-bottom:4px;cursor:pointer}
.ri{width:38px;height:38px;border-radius:10px;display:flex;align-items:center;justify-content:center;color:var(--dim);background:transparent;border:1px solid transparent;cursor:pointer;transition:all .15s}
.ri:hover{color:var(--text);background:#121622;border-color:var(--border)}
.ri.on{background:var(--accent-soft);color:#a5b4fc;border-color:rgba(99,102,241,.45)}
.ic{width:14px;height:14px;display:inline-block;vertical-align:-2px;flex-shrink:0;stroke:currentColor;fill:none;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
.ri .ic{width:18px;height:18px;vertical-align:0}
.rail-bot{margin-top:auto;display:flex;flex-direction:column;gap:8px;align-items:center}

/* Session Sidebar */
.side{width:236px;background:var(--side);border-right:1px solid var(--border);padding:12px;display:flex;flex-direction:column;gap:9px;flex-shrink:0}
.side.collapsed{display:none}
@media (max-width:960px){.side{width:204px;padding:10px}}
.newb{background:linear-gradient(135deg,#6366f1,#4f46e5);color:#fff;border:none;padding:9px 10px;border-radius:8px;font-size:12.5px;font-weight:600;cursor:pointer;display:flex;align-items:center;justify-content:center;gap:6px}
.newb:hover{filter:brightness(1.1)}
.ssearch{background:#131722;border:1px solid #222a3c;color:var(--text);padding:6px 9px;border-radius:7px;font-size:12px;outline:none;width:100%;user-select:text;-webkit-user-select:text}
.ssearch:focus{border-color:var(--accent)}
.sec{font-size:10.5px;color:var(--dim);font-weight:700;letter-spacing:.7px;text-transform:uppercase;margin-top:2px;display:flex;justify-content:space-between;align-items:center}
.hist{flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:3px}
.si{padding:7px 9px;border-radius:8px;font-size:12.5px;color:var(--muted);cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:5px;border-left:3px solid transparent}
.si:hover{background:#141926;color:var(--text)}
.si.on{background:#171d2b;color:#fff;border-left-color:var(--accent)}
.sacts{display:flex;align-items:center;gap:2px;opacity:0;transition:opacity .12s;flex-shrink:0}
.si:hover .sacts,.si.on .sacts{opacity:1}
.sbtn{opacity:.65;border:none;background:none;color:var(--muted);cursor:pointer;font-size:12.5px;line-height:1;padding:2px 4px;border-radius:4px}
.sbtn:hover{opacity:1;background:#222a3d;color:#fff}
.sbtn.del:hover{color:var(--err)}
.sren-in{background:#0d111a;border:1px solid var(--accent);color:#fff;font-size:12px;padding:2px 6px;border-radius:5px;width:100%;outline:none;user-select:text;-webkit-user-select:text}
.preset-box{border-top:1px solid var(--border);padding-top:10px;display:flex;flex-direction:column;gap:6px}
.plist{display:flex;flex-direction:column;gap:4px}
.pitem{background:#131722;border:1px solid #232a3b;color:#94a3b8;padding:7px 9px;border-radius:7px;font-size:12px;text-align:left;cursor:pointer;display:flex;justify-content:space-between;align-items:center}
.pitem:hover{border-color:#4f46e5;color:#e5e7eb}
.pitem.on{background:rgba(99,102,241,.18);border-color:#6366f1;color:#ffffff;font-weight:600}
.ptag{font-size:10.5px;color:#34d399;font-weight:600}

/* Main Area */
.main{flex:1;display:flex;flex-direction:column;min-width:0}
.subbar{height:42px;background:var(--bar);border-bottom:1px solid var(--border);padding:0 14px;display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:12.5px;flex-shrink:0;white-space:nowrap;overflow:hidden}
.sub-left{display:flex;align-items:center;gap:7px;flex:1 1 0;min-width:0;overflow:hidden}
#subTitle{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#subModel{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sub-right{display:flex;align-items:center;gap:6px;flex-shrink:0}
@media (max-width:920px){
  .ctx-badge{display:none}
}
@media (max-width:820px){
  .subbar{padding:0 10px;gap:6px}
  #subModel,#subModelDot{display:none}
}
.ctx-badge{font-size:11px;color:var(--dim);background:#141824;border:1px solid var(--border);padding:2px 7px;border-radius:999px;font-family:'JetBrains Mono',monospace}
.pill-btn{background:#151a27;border:1px solid var(--border);color:#cbd5e1;padding:4px 10px;border-radius:7px;font-size:11.5px;font-weight:600;cursor:pointer;white-space:nowrap;display:inline-flex;align-items:center;gap:5px;transition:all .14s}
.pill-btn:hover{border-color:var(--border2);color:#fff;background:#1a2030}
.pill-btn.on{background:var(--accent-soft);border-color:rgba(99,102,241,.55);color:#c7d2fe}
.seg{display:inline-flex;background:#121622;border:1px solid var(--border);border-radius:8px;padding:2px;gap:2px}
.seg button{background:transparent;border:none;color:var(--muted);padding:3px 10px;border-radius:6px;font-size:11.5px;font-weight:600;cursor:pointer;display:inline-flex;align-items:center;gap:5px;transition:all .12s}
.seg button:hover{color:#e2e8f0}
.seg button.on{background:var(--accent);color:#fff}
.wsbar{background:#0c0f17;border-bottom:1px solid var(--border);padding:6px 16px;display:flex;align-items:center;gap:8px;font-size:12px;flex-shrink:0}
.wsbar.hidden{display:none}
.cfgbar{background:#0d1019;border-bottom:1px solid var(--border);padding:10px 16px;display:flex;flex-direction:column;gap:8px;font-size:12px;flex-shrink:0}
.cfgbar.hidden{display:none}
.cfg-row{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.pipe-grid{display:flex;gap:8px;flex-wrap:wrap;padding-top:2px}
.pipe-card{background:#121623;border:1px solid var(--border2);border-radius:8px;padding:6px 10px;display:flex;align-items:center;gap:8px;font-size:11.5px;color:#cbd5e1}
.pipe-card b{color:#fff}
.pipe-card .pchip{background:#181e2e;border:1px solid #2b3550;color:#94a3b8;padding:2px 7px;border-radius:5px;font-size:11px;font-weight:600;cursor:pointer}
.pipe-card .pchip.on{background:var(--accent-soft);border-color:var(--accent);color:#c7d2fe}
.role-tag{display:inline-flex;align-items:center;gap:4px;font-size:11px;font-weight:700;padding:1px 7px;border-radius:999px;background:rgba(99,102,241,.18);color:#c7d2fe;border:1px solid rgba(99,102,241,.4);margin-right:6px}
.role-tag.build{background:rgba(52,211,153,.14);color:#6ee7b7;border-color:rgba(52,211,153,.35)}
.role-tag.review{background:rgba(245,158,11,.14);color:#fcd34d;border-color:rgba(245,158,11,.35)}
.ws-in{flex:1;background:#131722;border:1px solid var(--border2);color:#e5e7eb;padding:5px 10px;border-radius:7px;font-family:'JetBrains Mono',monospace;font-size:12px;outline:none;user-select:text;-webkit-user-select:text}
.ws-in:focus{border-color:var(--accent)}

/* Agent Tool Timeline & Colorized Diffs */
.tools-slot{display:flex;flex-direction:column;gap:4px}
details.tgroup{background:transparent;border:none;padding:0;font-size:12.5px;color:var(--muted)}
details.tgroup > summary{cursor:pointer;list-style:none;display:inline-flex;align-items:center;gap:7px;color:#94a3b8;font-weight:600;padding:3px 2px;user-select:none;-webkit-user-select:none;transition:color .12s}
details.tgroup > summary::-webkit-details-marker{display:none}
details.tgroup > summary:hover{color:#e2e8f0}
details.tgroup > summary::after{content:"›";font-size:14px;color:#64748b;transition:transform .15s;display:inline-block}
details.tgroup[open] > summary::after{transform:rotate(90deg)}
.tlist{margin:6px 0 4px 6px;padding-left:12px;border-left:1px solid #222a3d;display:flex;flex-direction:column;gap:4px}
details.tpill{background:transparent;border:none;padding:2px 0;font-size:12px;color:var(--muted)}
details.tpill summary{cursor:pointer;font-weight:500;color:#94a3b8;list-style:none;display:flex;align-items:center;justify-content:space-between;gap:10px;padding:3px 6px;border-radius:6px;user-select:none;-webkit-user-select:none}
details.tpill summary:hover{background:#151a27;color:#e2e8f0}
details.tpill summary::-webkit-details-marker{display:none}
details.tpill.err summary{color:#fca5a5}
details.tpill pre{margin:4px 0 6px 6px;padding:8px 10px;background:#090c12;border:1px solid #1e2536;border-radius:7px;white-space:pre-wrap;font-family:'JetBrains Mono',monospace;font-size:11.5px;line-height:1.5;max-height:260px;overflow-y:auto;color:#94a3b8;user-select:text;-webkit-user-select:text}
.tshot{max-width:340px;max-height:210px;border-radius:7px;border:1px solid var(--border2);margin:6px 0 4px 6px;cursor:zoom-in;display:block;transition:border-color .15s}
.tshot:hover{border-color:var(--accent)}
.url-bar{display:none;align-items:center;gap:7px;background:#0d111b;border:1px solid var(--border2);border-radius:9px;padding:6px 9px;flex-wrap:wrap}
.url-bar.open{display:flex}
.d-add{color:#34d399;background:rgba(52,211,153,.09);display:inline-block;width:100%}
.d-del{color:#fca5a5;background:rgba(248,113,113,.09);display:inline-block;width:100%}
.d-hunk{color:#818cf8;font-weight:600}
.scroll-btn{position:absolute;right:24px;bottom:108px;width:34px;height:34px;border-radius:50%;background:#181e2c;border:1px solid #2e3852;color:#e2e8f0;font-size:15px;cursor:pointer;display:none;align-items:center;justify-content:center;box-shadow:0 6px 18px rgba(0,0,0,.45);z-index:20}
.scroll-btn:hover{border-color:var(--accent);color:#fff}
.scroll-btn.show{display:flex}

.pane{flex:1;display:flex;flex-direction:column;min-height:0}
.pane.hidden{display:none}

/* Chat Stream — centered clean reading column, selectable text ONLY inside chatbox */
.messages{flex:1;overflow-y:auto;padding:24px 28px;display:flex;flex-direction:column;align-items:center;gap:18px;user-select:text;-webkit-user-select:text;outline:none}
.empty{margin:auto;text-align:center;max-width:540px;display:flex;flex-direction:column;align-items:center;gap:14px;color:var(--muted);user-select:none;-webkit-user-select:none}
.empty h2{color:#fff;font-size:20px;font-weight:700;letter-spacing:-.2px}
.empty p{font-size:13.5px;line-height:1.6}
.qchips{display:flex;flex-wrap:wrap;gap:8px;justify-content:center;margin-top:4px}
.qchip{background:#131722;border:1px solid var(--border);color:#cbd5e1;padding:6px 13px;border-radius:999px;font-size:12px;cursor:pointer;transition:all .14s}
.qchip:hover{border-color:var(--accent);color:#fff;background:rgba(99,102,241,.14)}
.uwrap{width:100%;max-width:900px;display:flex;flex-direction:column;align-items:flex-end;gap:4px}
.mu{background:var(--user-bg);border:1px solid var(--user-bd);padding:11px 16px;border-radius:14px 14px 4px 14px;max-width:78%;width:fit-content;font-size:14px;line-height:1.55;white-space:pre-wrap;word-break:break-word}
.mu img{max-width:260px;border-radius:8px;margin-top:8px;display:block;cursor:zoom-in;border:1px solid var(--border2);transition:border-color .15s}
.mu img:hover{border-color:var(--accent)}
.uacts{display:flex;gap:4px;opacity:0;transition:opacity .14s;user-select:none;-webkit-user-select:none}
.uwrap:hover .uacts{opacity:1}
.lightbox{position:fixed;inset:0;background:rgba(7,9,14,.88);backdrop-filter:blur(6px);display:none;flex-direction:column;align-items:center;justify-content:center;gap:14px;z-index:200;padding:24px}
.lightbox.open{display:flex}
.lightbox img{max-width:92vw;max-height:78vh;border-radius:10px;border:1px solid var(--border2);box-shadow:0 20px 60px rgba(0,0,0,.65)}
.lb-bar{display:flex;gap:10px;align-items:center}
.ma{background:var(--card);border:1px solid var(--border);border-radius:14px;padding:16px 20px;display:flex;flex-direction:column;gap:10px;max-width:900px;width:100%;transition:border-color .15s}
.ma:hover{border-color:#20293d}
.ameta{display:flex;justify-content:space-between;align-items:center;gap:10px;font-size:11.5px;color:var(--muted);user-select:none;-webkit-user-select:none}
.ameta-r{display:flex;align-items:center;gap:8px}
.speed{color:var(--ok);font-weight:600;font-variant-numeric:tabular-nums}
.mactions{display:flex;align-items:center;gap:6px;margin-top:2px;padding-top:8px;border-top:1px solid #161c2a;user-select:none;-webkit-user-select:none;opacity:.75;transition:opacity .15s}
.ma:hover .mactions{opacity:1}
.act-btn{background:transparent;border:1px solid transparent;color:var(--dim);padding:3px 8px;border-radius:6px;font-size:11.5px;font-weight:600;cursor:pointer;display:inline-flex;align-items:center;gap:4px;transition:all .12s}
.act-btn:hover{background:#181f2e;border-color:var(--border2);color:var(--text)}
.act-btn.good{background:rgba(52,211,153,.14);border-color:#34d399;color:#34d399}
.act-btn.bad{background:rgba(248,113,113,.14);border-color:#f87171;color:#fca5a5}

/* Clean Loading & Thinking indicators */
@keyframes pulse{0%,100%{opacity:.35;transform:scale(.85)}50%{opacity:1;transform:scale(1.1)}}
.status-pill{display:inline-flex;align-items:center;gap:8px;background:#141927;border:1px solid #28334d;color:#a5b4fc;padding:6px 12px;border-radius:999px;font-size:12px;font-weight:600;width:fit-content;user-select:none;-webkit-user-select:none}
.pdot{width:7px;height:7px;border-radius:50%;background:#818cf8;animation:pulse 1.2s ease-in-out infinite}
details.think{background:transparent;border:none;padding:0;font-size:12.5px;color:var(--muted)}
details.think summary{cursor:pointer;font-weight:600;color:#94a3b8;list-style:none;display:inline-flex;align-items:center;gap:6px;padding:2px 2px;user-select:none;-webkit-user-select:none}
details.think summary:hover{color:#c7d2fe}
details.think summary::-webkit-details-marker{display:none}
details.think summary::after{content:"›";font-size:14px;color:#64748b;transition:transform .15s;display:inline-block}
details.think[open] summary::after{transform:rotate(90deg)}
details.think pre{margin-top:6px;padding:8px 12px;border-left:2px solid #2b3550;background:#0d111b;border-radius:0 8px 8px 0;white-space:pre-wrap;font-family:inherit;line-height:1.55;color:#9aa7bd;max-height:280px;overflow-y:auto}

/* Rich Markdown Rendering */
.abody{font-size:14px;line-height:1.68;color:var(--text);word-break:break-word}
.abody p{margin-bottom:10px}.abody p:last-child{margin-bottom:0}
.abody h1{font-size:18px;font-weight:700;color:#fff;margin:14px 0 8px;padding-bottom:5px;border-bottom:1px solid var(--border)}
.abody h2{font-size:15.5px;font-weight:700;color:#f1f5f9;margin:14px 0 6px}
.abody h3{font-size:14px;font-weight:700;color:#c7d2fe;margin:12px 0 5px}
.abody hr{border:none;border-top:1px solid var(--border);margin:14px 0}
.abody ul,.abody ol{margin:8px 0 10px 20px}
.abody li{margin-bottom:4px}
.abody blockquote{border-left:3px solid var(--accent);padding:4px 12px;margin:8px 0;color:var(--muted);background:#0d111a;border-radius:0 6px 6px 0}
.abody code{background:#181e2c;padding:2px 6px;border-radius:5px;font-family:'JetBrains Mono',monospace;font-size:12.5px;color:#c7d2fe}
.abody table{width:100%;border-collapse:collapse;margin:10px 0;font-size:13px;border:1px solid var(--border2);border-radius:8px;overflow:hidden}
.abody th{background:#151b29;color:#e2e8f0;font-weight:600;text-align:left;padding:7px 11px;border-bottom:1px solid var(--border2)}
.abody td{padding:7px 11px;border-bottom:1px solid var(--border);color:#cbd5e1}
.abody tr:last-child td{border-bottom:none}
.codeblock{background:var(--code-bg);border:1px solid var(--border2);border-radius:9px;margin:10px 0;overflow:hidden}
.codehdr{background:#141824;padding:5px 12px;font-size:11.5px;color:var(--muted);display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid var(--border);user-select:none;-webkit-user-select:none}
.codeblock pre{padding:12px 14px;overflow-x:auto;font-family:'JetBrains Mono',monospace;font-size:12.5px;line-height:1.55;margin:0}
.codeblock pre code{background:none;padding:0;color:#e2e8f0}

/* Composer */
.comp-wrap{padding:8px 20px 14px;flex-shrink:0;display:flex;justify-content:center}
.cbox{width:100%;max-width:900px;background:var(--panel);border:1px solid var(--border2);border-radius:13px;padding:10px 12px;display:flex;flex-direction:column;gap:8px;box-shadow:0 8px 26px rgba(0,0,0,.28);transition:border-color .15s}
.cbox:focus-within{border-color:var(--accent)}
.cbox.gate-active{border-color:rgba(99,102,241,.65);box-shadow:0 0 0 1px rgba(99,102,241,.2),0 8px 26px rgba(0,0,0,.3)}
textarea{width:100%;background:transparent;border:none;color:var(--text);font-size:14px;resize:none;outline:none;min-height:38px;max-height:180px;line-height:1.5;user-select:text;-webkit-user-select:text}
.cbar{display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:nowrap}
.cbar-l,.cbar-r{display:flex;align-items:center;gap:6px;flex-shrink:0}
.icon-pill{background:transparent;border:1px solid transparent;color:var(--muted);padding:5px 8px;border-radius:7px;font-size:12px;font-weight:500;cursor:pointer;white-space:nowrap;display:inline-flex;align-items:center;gap:5px;transition:all .14s;flex-shrink:0}
.icon-pill:hover{background:#181f2e;border-color:var(--border);color:#fff}
.icon-pill.on{background:var(--accent-soft);border-color:rgba(99,102,241,.45);color:#c7d2fe}
@media (max-width:860px){.icon-pill .ip-lbl{display:none}.icon-pill{padding:6px 7px}}
.img-prev{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.img-prev img{height:52px;border-radius:6px;border:1px solid var(--border2);cursor:pointer}
.doc-pill{display:inline-flex;align-items:center;gap:6px;background:#161c2b;border:1px solid var(--border2);color:#cbd5e1;padding:4px 9px;border-radius:7px;font-size:11.5px;cursor:pointer}
.doc-pill:hover{border-color:var(--err);color:#fff}
.u-docs{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.u-doc{display:inline-flex;align-items:center;gap:5px;background:#111624;border:1px solid var(--border2);color:#a5b4fc;padding:3px 8px;border-radius:6px;font-size:11.5px;font-family:'JetBrains Mono',monospace}
.approve-bar{background:#131724;border:1px solid rgba(245,158,11,.42);border-radius:10px;padding:10px 12px;display:flex;flex-direction:column;gap:8px;font-size:12px}
.approve-bar code{display:block;background:#090c12;border:1px solid var(--border2);padding:6px 9px;border-radius:6px;color:#fcd34d;font-family:'JetBrains Mono',monospace;white-space:pre-wrap;word-break:break-all}
.approve-acts{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
/* Antigravity-style minimal Plan Review & Interactive Question Cards */
.plan-gate{width:100%;max-width:900px;background:#10141f;border:1px solid #222b40;border-radius:11px;padding:10px 14px;display:flex;align-items:center;justify-content:space-between;gap:12px}
.pg-left{display:flex;align-items:center;gap:10px;min-width:0}
.pg-ico{width:28px;height:28px;border-radius:7px;background:rgba(99,102,241,.14);border:1px solid rgba(99,102,241,.3);color:#a5b4fc;display:flex;align-items:center;justify-content:center;flex-shrink:0}
.pg-txt{min-width:0}
.pg-title{font-size:12.5px;font-weight:600;color:#f1f5f9;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pg-sub{font-size:11.5px;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:1px}
.pg-acts{display:flex;align-items:center;gap:6px;flex-shrink:0}
.gate-card{width:100%;max-width:900px;background:#10141f;border:1px solid #232c42;border-radius:11px;padding:12px 14px;display:flex;flex-direction:column;gap:9px}
.gate-hdr{display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:12.5px;font-weight:600;color:#e2e8f0}
.gate-sub{font-size:13px;color:var(--text);line-height:1.5}
.gate-opts{display:flex;flex-direction:column;gap:5px}
.gate-opt{background:#151a29;border:1px solid var(--border);color:#e2e8f0;padding:8px 11px;border-radius:8px;font-size:12.5px;font-weight:500;cursor:pointer;text-align:left;display:flex;align-items:center;gap:9px;transition:all .12s;width:100%}
.gate-opt:hover{border-color:var(--accent);background:rgba(99,102,241,.14);color:#fff}
.gate-num{width:19px;height:19px;border-radius:5px;background:#1e2538;color:#94a3b8;font-size:11px;font-weight:700;display:inline-flex;align-items:center;justify-content:center;flex-shrink:0}
.gate-opt:hover .gate-num{background:var(--accent);color:#fff}
.gate-in{width:100%;background:#0b0f18;border:1px solid var(--border2);color:var(--text);padding:7px 10px;border-radius:8px;font-size:12.5px;outline:none;user-select:text;-webkit-user-select:text}
.gate-in:focus{border-color:var(--accent)}
.pack-row{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:9px 0;border-bottom:1px solid var(--border);font-size:12.5px}
.pack-row:last-child{border-bottom:none}
.sec-wrap{position:relative;display:inline-flex}
.sec-pop{position:absolute;right:0;bottom:calc(100% + 10px);width:320px;background:#121622;border:1px solid var(--border2);border-radius:12px;padding:8px;box-shadow:0 16px 44px rgba(0,0,0,.65);display:none;flex-direction:column;gap:4px;z-index:80}
.sec-pop.open{display:flex}
.sec-hdr{font-size:11px;color:var(--dim);font-weight:600;padding:4px 8px 6px;display:flex;justify-content:space-between;align-items:center}
.sec-opt{background:transparent;border:1px solid transparent;border-radius:8px;padding:8px 10px;text-align:left;cursor:pointer;display:flex;align-items:flex-start;gap:10px;color:var(--text);transition:all .12s;width:100%}
.sec-opt:hover{background:#181e2e;border-color:var(--border)}
.sec-opt.on{background:rgba(99,102,241,.13);border-color:rgba(99,102,241,.4)}
.sec-opt .s-title{font-size:12.5px;font-weight:600;color:#fff;display:flex;align-items:center;gap:6px}
.sec-opt .s-desc{font-size:11.5px;color:var(--muted);margin-top:2px;line-height:1.4}
.sec-opt .s-chk{margin-left:auto;color:#a5b4fc;font-size:13px;font-weight:700}

/* Live Agent Task Checklist & Antigravity-style Changes Review Bar */
.plan-box{background:#0e121d;border:1px solid #222b40;border-radius:10px;padding:9px 12px;display:flex;flex-direction:column;gap:5px;font-size:12.5px}
.plan-hdr{font-size:11px;font-weight:700;color:#94a3b8;text-transform:uppercase;letter-spacing:.5px;display:flex;justify-content:space-between}
.plan-step{display:flex;align-items:center;gap:8px;color:#cbd5e1;padding:2px 0}
.plan-step.done{color:#64748b}
.plan-step.in_progress{color:#fff;font-weight:600}
.plan-step.failed{color:#fca5a5}
.p-ico{width:14px;height:14px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;font-size:10px;flex-shrink:0}
.p-ico.pending{border:1.5px solid #475569}
.p-ico.in_progress{border:1.5px solid #818cf8;background:rgba(129,140,248,.22);color:#c7d2fe}
.p-ico.done{background:rgba(52,211,153,.18);border:1px solid rgba(52,211,153,.5);color:#34d399}
.p-ico.failed{background:rgba(248,113,113,.18);border:1px solid rgba(248,113,113,.5);color:#f87171}
.chg-bar{background:#0f1420;border:1px solid #232c42;border-radius:9px;padding:7px 12px;display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:12px;user-select:none;-webkit-user-select:none}
.chg-stats{display:flex;align-items:center;gap:8px;color:#cbd5e1;font-weight:600}
.chg-add{color:#34d399;font-family:'JetBrains Mono',monospace}
.chg-del{color:#f87171;font-family:'JetBrains Mono',monospace}

/* Composer @file & /slash Autocomplete Menu */
.ac-pop{position:absolute;left:0;bottom:calc(100% + 8px);width:min(440px,100%);max-height:230px;overflow-y:auto;background:#121622;border:1px solid var(--border2);border-radius:10px;padding:5px;box-shadow:0 16px 40px rgba(0,0,0,.65);display:none;flex-direction:column;gap:2px;z-index:90}
.ac-pop.open{display:flex}
.ac-item{padding:6px 10px;border-radius:7px;font-size:12.5px;color:#cbd5e1;cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:10px}
.ac-item:hover,.ac-item.sel{background:rgba(99,102,241,.2);color:#fff}
.ac-sub{font-size:11px;color:var(--dim);font-family:'JetBrains Mono',monospace;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

/* Review Diff Modal */
.rev-modal{width:min(920px,94vw);max-height:84vh;background:#0f131e;border:1px solid var(--border2);border-radius:14px;display:flex;flex-direction:column;overflow:hidden;box-shadow:0 24px 70px rgba(0,0,0,.75)}
.rev-hdr{padding:12px 16px;background:#131826;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;align-items:center;gap:12px}
.rev-body{padding:14px 16px;overflow-y:auto;display:flex;flex-direction:column;gap:12px;user-select:text;-webkit-user-select:text}
.rev-file{background:#090c12;border:1px solid #1e2536;border-radius:9px;overflow:hidden}
.rev-fhdr{padding:6px 12px;background:#121725;border-bottom:1px solid #1e2536;font-size:12px;font-family:'JetBrains Mono',monospace;color:#cbd5e1;display:flex;justify-content:space-between}
.rev-file pre{padding:10px 12px;margin:0;font-family:'JetBrains Mono',monospace;font-size:11.5px;line-height:1.5;overflow-x:auto;white-space:pre-wrap}
.send{background:var(--accent);color:#fff;border:none;padding:6px 14px;border-radius:8px;font-size:12.5px;font-weight:600;cursor:pointer;white-space:nowrap;flex-shrink:0;display:inline-flex;align-items:center;gap:5px;transition:background .14s}
.send:hover{background:var(--accent2)}
.send:disabled{opacity:.5;cursor:default}
.stop-ic{background:#1a2030;border:1px solid var(--border2);color:#e2e8f0;width:30px;height:30px;border-radius:8px;cursor:pointer;display:none;align-items:center;justify-content:center;flex-shrink:0;transition:all .14s}
.stop-ic:hover{border-color:var(--err);color:var(--err);background:rgba(248,113,113,.12)}

/* Agent & Hardware Cards */
.center-card{margin:auto;width:min(560px,92%);background:var(--card);border:1px solid var(--border2);border-radius:14px;padding:24px;display:flex;flex-direction:column;gap:14px}
.center-card h2{font-size:17.5px;font-weight:700}
.center-card p{font-size:13.5px;color:var(--muted);line-height:1.6}
.stat-row{display:flex;justify-content:space-between;font-size:13px;padding:8px 0;border-bottom:1px solid var(--border)}
.vbar{height:8px;background:#1a2030;border-radius:5px;overflow:hidden}
.vfill{height:100%;width:0%;background:linear-gradient(90deg,#6366f1,#34d399);transition:width .3s}

/* Bottom Hardware Status Bar */
.foot{height:32px;background:var(--foot);border-top:1px solid var(--border);padding:0 12px;display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:11.5px;color:var(--muted);flex-shrink:0;white-space:nowrap;overflow:hidden}
.fgrp{display:flex;gap:12px;align-items:center;white-space:nowrap}
.dot{width:8px;height:8px;border-radius:50%;background:var(--ok);box-shadow:0 0 7px var(--ok);display:inline-block;margin-right:5px}
.dot.standby{background:var(--accent2);box-shadow:0 0 6px rgba(129,140,248,.6)}
.dot.off{background:var(--err);box-shadow:none}
.ans-now-btn{background:rgba(99,102,241,.22);border:1px solid rgba(129,140,248,.5);color:#e0e7ff;padding:2px 9px;border-radius:999px;font-size:11px;font-weight:600;cursor:pointer;margin-left:4px;transition:all .12s}
.ans-now-btn:hover{background:var(--accent);color:#fff}
.fbtn{background:#181f2e;border:1px solid var(--border2);color:#e2e8f0;padding:3px 10px;border-radius:5px;font-size:11px;font-weight:600;cursor:pointer}
.fbtn:hover{border-color:var(--accent);color:#fff}

.toast{position:fixed;bottom:44px;right:16px;background:#151a28;border:1px solid var(--accent);color:#fff;padding:8px 14px;border-radius:8px;font-size:12px;opacity:0;transition:opacity .2s;pointer-events:none;z-index:99}
.toast.show{opacity:1}
</style>
</head>
<body>
<div class="wrap">
  <div class="rail">
    <img class="rlogo" src="/icon.svg" alt="Krater" title="Krater Studio" onclick="switchView('chat')">
    <button class="ri on" id="navChat" title="Chat &amp; Local Agent" onclick="switchView('chat')">
      <svg class="ic" viewBox="0 0 24 24"><path d="M21 12a8 8 0 0 1-11.5 7.2L4 21l1.8-5.5A8 8 0 1 1 21 12Z"/></svg>
    </button>
    <button class="ri" id="navAgent" title="OpenCode Hub" onclick="switchView('agent')">
      <svg class="ic" viewBox="0 0 24 24"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>
    </button>
    <button class="ri" id="navHw" title="Hardware &amp; Benchmarks" onclick="switchView('hw')">
      <svg class="ic" viewBox="0 0 24 24"><rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 1v3M15 1v3M9 20v3M15 20v3M20 9h3M20 14h3M1 9h3M1 14h3"/></svg>
    </button>
    <div class="rail-bot">
      <button class="ri" title="Toggle Sidebar (Ctrl+B)" onclick="toggleSide()">
        <svg class="ic" viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="9" y1="4" x2="9" y2="20"/></svg>
      </button>
    </div>
  </div>

  <div class="side" id="side">
    <button class="newb" onclick="newChat()" title="Start a new session (Ctrl+N)">+ New Session</button>
    <input class="ssearch" id="histSearch" placeholder="Filter conversations..." oninput="renderHist()">
    <div class="sec"><span>Conversations</span><span id="histCount" style="color:#475569"></span></div>
    <div class="hist" id="hist"></div>
    <div class="preset-box">
      <div class="sec" style="margin-top:0">Model Preset</div>
      <div class="plist" id="presetList"></div>
    </div>
  </div>

  <div class="main">
    <div class="subbar">
      <div class="sub-left">
        <b id="subTitle" style="color:var(--text)">Chat</b>
        <span id="subModelDot" style="color:var(--dim)">·</span>
        <span id="subModel" style="color:#a5b4fc;font-weight:600">qwen4-128k</span>
        <span class="ctx-badge" id="ctxBadge" title="Estimated active session context size">~0 / 128K</span>
      </div>
      <div class="sub-right">
        <div class="seg" title="Switch between Chat and Local Coding Agent (Ctrl+Shift+A)">
          <button id="modeChat" class="on" onclick="setMode('chat')">Chat</button>
          <button id="modeAgent" onclick="setMode('agent')"><svg class="ic" viewBox="0 0 24 24"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg><span>Agent</span></button>
        </div>
        <button class="pill-btn on" id="thinkBtn" onclick="cycleThinkEffort()" title="Click to cycle Thinking Effort:&#10;• High — Full deep reasoning (best for debugging, planning &amp; complex code)&#10;• Low — Brief light reasoning (faster first answer, good for medium tasks)&#10;• Off — Direct instant replies (best for quick Q&amp;A, edits, JSON &amp; vision)">Think: High</button>
        <button class="pill-btn" id="cfgBtn" onclick="toggleCfg()" title="Params, System Prompt, Multi-Agent Pipeline &amp; Export"><svg class="ic" viewBox="0 0 24 24"><line x1="4" y1="6" x2="20" y2="6"/><line x1="4" y1="12" x2="20" y2="12"/><line x1="4" y1="18" x2="20" y2="18"/><circle cx="9" cy="6" r="2" fill="var(--bar)"/><circle cx="15" cy="12" r="2" fill="var(--bar)"/><circle cx="11" cy="18" r="2" fill="var(--bar)"/></svg><span>Params</span></button>
      </div>
    </div>

    <!-- Generation Parameters Drawer (Sampling, System Prompt, Multi-Agent Pipeline & Export) -->
    <div class="cfgbar hidden" id="cfgBar">
      <div class="cfg-row">
        <div id="globalTempWrap" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;transition:opacity .15s">
          <span style="color:#a5b4fc;font-weight:600">Temperature</span>
          <div class="seg" id="tempSeg">
            <button onclick="setTemp('auto')" id="t_auto">Default</button>
            <button onclick="setTemp('0.2')" id="t_02">0.2 Precise</button>
            <button onclick="setTemp('0.6')" id="t_06">0.6 Balanced</button>
            <button onclick="setTemp('0.9')" id="t_09">0.9 Creative</button>
          </div>
          <span id="tempScopeHint" style="display:none;color:var(--dim);font-size:11px">(Chat &amp; Single Agent)</span>
        </div>
        <div style="display:flex;align-items:center;gap:6px;margin-left:auto;flex-wrap:wrap">
          <button class="pill-btn" id="webBtn" onclick="toggleWebAccess()" title="Opt-in Website Reader &amp; Visual Headless Browser (Off / Air-Gapped by default)"><svg class="ic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg><span id="webBtnLbl">Web: Off</span></button>
          <button class="pill-btn" id="jsonBtn" onclick="toggleJsonMode()" title="Grammar-constrained JSON output mode (Chat mode)">JSON: Off</button>
          <button class="pill-btn" onclick="exportChatMd()" title="Export active conversation as Markdown (.md)"><svg class="ic" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>Export .md</button>
          <button class="pill-btn" onclick="openAgentWindow()" title="Launch external OpenCode window">OpenCode ↗</button>
        </div>
      </div>
      <div style="display:flex;align-items:center;gap:8px">
        <span style="color:#a5b4fc;font-weight:600;white-space:nowrap">System Prompt</span>
        <input class="ws-in" id="sysPromptInput" placeholder="Optional global instructions (e.g. 'Reply concisely in C++20 / Python 3.12 without filler')" oninput="saveSysPrompt(this.value)">
        <button class="pill-btn" onclick="saveSysPrompt('');document.getElementById('sysPromptInput').value='';toast('Cleared custom system prompt')">Clear</button>
      </div>
      <div class="cfg-row" style="border-top:1px solid #192030;padding-top:8px">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <span style="color:#a5b4fc;font-weight:600">Agent Workflow</span>
          <div class="seg" title="Single Agent runs one loop; Pipeline splits big coding tasks across specialist agents with fresh contexts">
            <button onclick="setPipelineMode('single')" id="pm_single">Single Agent</button>
            <button onclick="setPipelineMode('plan-build')" id="pm_plan-build">Plan → Build</button>
            <button onclick="setPipelineMode('plan-build-review')" id="pm_plan-build-review">Plan → Build → Review</button>
          </div>
          <button class="pill-btn on" id="planGateBtn" onclick="togglePlanGate()" title="Pause after Planner so you can review the plan and answer open questions before Builder starts editing">Review Plan: On</button>
        </div>
        <span id="pipeHint" style="color:var(--dim);font-size:11px">Each specialist runs in an isolated context and uses its own Think &amp; Temp below (overrides top-bar Think)</span>
      </div>
      <div class="pipe-grid" id="pipeGrid" style="display:none">
        <div class="pipe-card">
          <b>Planner</b><span style="color:var(--dim)">Read-only</span>
          <button class="pchip" id="ps_plan_think" onclick="cycleStageThink('plan')">Think: High</button>
          <button class="pchip" id="ps_plan_temp" onclick="cycleStageTemp('plan')">T:0.2</button>
        </div>
        <div class="pipe-card">
          <b>Builder</b><span style="color:var(--dim)">Edit + Run</span>
          <button class="pchip" id="ps_build_think" onclick="cycleStageThink('build')">Think: Off</button>
          <button class="pchip" id="ps_build_temp" onclick="cycleStageTemp('build')">T:0.2</button>
        </div>
        <div class="pipe-card" id="pipeReviewCard">
          <b>Reviewer</b><span style="color:var(--dim)">Audit + Test</span>
          <button class="pchip" id="ps_review_think" onclick="cycleStageThink('review')">Think: High</button>
          <button class="pchip" id="ps_review_temp" onclick="cycleStageTemp('review')">T:0.2</button>
        </div>
      </div>
    </div>

    <div class="wsbar hidden" id="wsBar">
      <svg class="ic" style="color:#a5b4fc" viewBox="0 0 24 24"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>
      <input class="ws-in" id="wsInput" placeholder="Workspace folder path (e.g. ~/projects/my-app)" oninput="saveWorkspace(this.value)">
      <button class="pill-btn" id="gitBadge" style="display:none" onclick="openWorkspaceGitModal()" title="Click to review live workspace Git status &amp; diff"></button>
      <span class="ctx-badge" id="agentsMdBadge" style="display:none;color:var(--ok);border-color:rgba(52,211,153,.4);background:rgba(52,211,153,.1)" title="Workspace AGENTS.md detected and auto-loaded into Agent Mode">✓ AGENTS.md</span>
      <button class="pill-btn" onclick="pickWorkspace()">Browse</button>
      <button class="pill-btn" id="stepBtn" onclick="cycleMaxSteps()" title="Click to toggle max autonomous agent steps (250 / ∞ / 80)">Steps: 250</button>
    </div>

    <!-- Chatbox View -->
    <div class="pane" id="paneChat" style="position:relative">
      <div class="messages" id="messages" tabindex="0"></div>
      <button class="scroll-btn" id="scrollBtn" title="Scroll to bottom" onclick="scrollToBottom()">↓</button>
      <div class="comp-wrap">
        <div class="cbox" style="position:relative">
          <div class="ac-pop" id="acPop"></div>
          <div class="img-prev" id="imgPrev"></div>
          <div class="url-bar" id="urlBar">
            <svg class="ic" style="color:#a5b4fc" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>
            <input class="ws-in" id="urlRefInput" placeholder="https://docs... or http://localhost:3000 (Enter to attach clean text)">
            <button class="pill-btn" id="urlReadBtn" onclick="submitUrlBar(false)" title="Fetch clean Markdown &amp; code blocks from URL">Read Text</button>
            <button class="pill-btn on" id="urlSnapBtn" onclick="submitUrlBar(true)" title="Render live webpage in isolated headless browser and attach BOTH screenshot (for Qwen4 vision) + page text">Visual + Text</button>
            <button class="pill-btn" onclick="toggleUrlBar(false)" title="Close URL bar">×</button>
          </div>
          <textarea id="prompt" placeholder="Message local LLM... (Type @ to mention workspace files, / for commands, Ctrl+V image)"></textarea>
          <div class="cbar">
            <div class="cbar-l">
              <label class="icon-pill" style="cursor:pointer" title="Attach images, PDFs, or text/code files"><svg class="ic" viewBox="0 0 24 24"><path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg><span class="ip-lbl">Attach</span><input type="file" id="imgFile" accept="image/*,.pdf,.txt,.md,.csv,.json,.py,.js,.ts,.cpp,.c,.h,.hpp,.rs,.go,.sh,.yaml,.yml,.toml,.log" multiple hidden onchange="attachFiles(event)"></label>
              <button class="icon-pill" id="urlBarBtn" onclick="toggleUrlBar()" title="Point Qwen4 to a reference website or local dev server URL (/web or /snap)"><svg class="ic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg><span class="ip-lbl">URL</span></button>
            </div>
            <div class="cbar-r">
              <div class="sec-wrap" id="secWrap">
                <button class="pill-btn" id="secBtn" onclick="toggleSecPop(event)" title="Agent Execution &amp; Sandbox Policy"></button>
                <div class="sec-pop" id="secPop">
                  <div class="sec-hdr"><span>Execution Policy</span><span id="sbStatus" style="color:var(--ok)">bwrap sandbox</span></div>
                  <button class="sec-opt" id="so_review" onclick="setSecurityPolicy('review')">
                    <svg class="ic" style="margin-top:2px;color:#a5b4fc" viewBox="0 0 24 24"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>
                    <div style="flex:1"><div class="s-title">Request Review</div><div class="s-desc">Run commands in Linux sandbox; ask before edits and shell commands.</div></div>
                    <span class="s-chk" id="ck_review"></span>
                  </button>
                  <button class="sec-opt" id="so_auto" onclick="setSecurityPolicy('auto')">
                    <svg class="ic" style="margin-top:2px;color:#34d399" viewBox="0 0 24 24"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
                    <div style="flex:1"><div class="s-title">Auto</div><div class="s-desc">Sandboxed execution; ask only before sensitive or destructive commands.</div></div>
                    <span class="s-chk" id="ck_auto"></span>
                  </button>
                  <button class="sec-opt" id="so_turbo" onclick="setSecurityPolicy('turbo')">
                    <svg class="ic" style="margin-top:2px;color:#f59e0b" viewBox="0 0 24 24"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>
                    <div style="flex:1"><div class="s-title">Turbo</div><div class="s-desc">Run all commands directly on host without sandbox or prompts.</div></div>
                    <span class="s-chk" id="ck_turbo"></span>
                  </button>
                </div>
              </div>
              <button class="stop-ic" id="stopBtn" onclick="stopGen()" title="Stop generation (Esc)"><svg class="ic" style="width:12px;height:12px;fill:currentColor;stroke:none" viewBox="0 0 24 24"><rect x="5" y="5" width="14" height="14" rx="2"/></svg></button>
              <button class="send" id="sendBtn" onclick="sendMsg()">Send ↵</button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- Coding Agent View -->
    <div class="pane hidden" id="paneAgent">
      <div class="center-card">
        <h2>OpenCode External Coding Agent</h2>
        <p>Krater Studio includes a built-in <b>⚡ Agent</b> mode right in the Chatbox tab. If you also installed OpenCode (<code>--with-opencode</code>), you can launch its dedicated multi-pane IDE window here.</p>
        <div class="stat-row"><span>OpenCode Server (127.0.0.1:4096)</span><b id="agentSt" style="color:var(--ok)">● Online</b></div>
        <div class="stat-row"><span>Login Username (first time only)</span><b>opencode</b></div>
        <div style="display:flex;gap:10px;margin-top:6px;flex-wrap:wrap">
          <button class="send" style="padding:10px 18px" onclick="switchView('chat');setMode('agent')">Use Built-In ⚡ Agent</button>
          <button class="pill-btn" style="padding:10px 14px" onclick="openAgentWindow()">Launch OpenCode Window ↗</button>
          <button class="pill-btn" style="padding:10px 14px" onclick="copyPw()">Copy Login Password</button>
        </div>
      </div>
    </div>

    <!-- Hardware, Benchmarks & Local Tools View -->
    <div class="pane hidden" id="paneHw" style="overflow-y:auto;padding:24px 0">
      <div style="display:flex;flex-direction:column;gap:16px;width:min(680px,92%);margin:0 auto">
        <div class="center-card" style="margin:0;width:100%">
          <h2>AMD GPU Hardware &amp; Services</h2>
          <div style="display:flex;flex-direction:column;gap:6px">
            <div style="display:flex;justify-content:space-between;font-size:13px"><span>VRAM Usage</span><b id="hwVram">--</b></div>
            <div class="vbar"><div class="vfill" id="hwFill"></div></div>
          </div>
          <div class="stat-row"><span>GPU Temp / Hotspot / Power</span><b id="hwGpu">--</b></div>
          <div class="stat-row"><span>GPU Clock / Load / Profile</span><b id="hwClk">--</b></div>
          <div class="stat-row"><span>CPU Scaling Governor</span><b id="hwCpu">--</b></div>
          <div class="stat-row"><span>Krater Engine (port 8085)</span><b id="hwKrater">--</b></div>
          <div class="stat-row"><span>OpenCode Server (port 4096)</span><b id="hwOc">--</b></div>
          <div style="display:flex;gap:10px;margin-top:6px;flex-wrap:wrap">
            <button class="send" style="padding:9px 16px" onclick="freeVram()">Unload Model &amp; Free VRAM</button>
            <button class="pill-btn" style="padding:9px 14px" onclick="svcAction('restart')">Restart Services</button>
            <button class="pill-btn" style="padding:9px 14px" onclick="svcAction('stop')">Stop Services</button>
          </div>
        </div>

        <div class="center-card" style="margin:0;width:100%">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
            <h2>In-App Live Benchmark &amp; Leaderboard</h2>
            <div style="display:flex;gap:8px;align-items:center">
              <button class="send" id="benchBtn" style="padding:7px 14px" onclick="runBenchmark('quick')">▶ Quick Bench</button>
              <button class="pill-btn" id="benchFullBtn" style="padding:7px 12px" onclick="runBenchmark('full')">Full 25K Bench</button>
              <button class="pill-btn" style="padding:7px 10px" onclick="clearBenchBoard()" title="Clear saved benchmark rows">Clear</button>
            </div>
          </div>
          <p style="font-size:12.5px">Streams live task speeds from your active preset (<b id="benchModel">qwen4-128k</b>) and records results to your local leaderboard.</p>
          <pre id="benchOut" style="display:none;background:#090c12;border:1px solid var(--border2);border-radius:8px;padding:10px 12px;font-family:'JetBrains Mono',monospace;font-size:11.5px;line-height:1.5;max-height:210px;overflow-y:auto;color:#cbd5e1;white-space:pre-wrap;user-select:text;-webkit-user-select:text"></pre>
          <div id="benchBoard"></div>
        </div>

        <div class="center-card" style="margin:0;width:100%">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:10px">
            <h2>Krater Model Packs (.basalt)</h2>
            <button class="pill-btn" onclick="loadModelPacks()">Refresh</button>
          </div>
          <p style="font-size:12.5px">Download &amp; splice official high-speed Krater packs via <code>krater/models.py</code>. Restart Krater after installing a new pack to load its presets.</p>
          <div id="modelPackList"></div>
          <pre id="packOut" style="display:none;background:#090c12;border:1px solid var(--border2);border-radius:8px;padding:10px 12px;font-family:'JetBrains Mono',monospace;font-size:11.5px;line-height:1.5;max-height:180px;overflow-y:auto;color:#cbd5e1;white-space:pre-wrap;user-select:text;-webkit-user-select:text"></pre>
        </div>

        <div class="center-card" style="margin:0;width:100%">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:10px">
            <h2>Opt-In Website Reader &amp; Visual Browser</h2>
            <button class="pill-btn" id="webHwToggle" onclick="toggleWebAccess()">Off (Air-Gapped)</button>
          </div>
          <p style="font-size:12.5px">Off by default. When enabled, you can attach any reference URL via the composer <b>URL</b> button (<code>/web &lt;url&gt;</code> or <code>/snap &lt;url&gt;</code>), and Agent Mode gains <code>fetch_webpage</code> (clean Markdown) + <code>inspect_webpage</code> (1280×860 live screenshot passed to Qwen4's vision encoder).</p>
          <div class="stat-row" style="border-bottom:none;padding-bottom:0"><span>Headless Visual Renderer (Ephemeral Profile)</span><b id="hwBrowser" style="color:var(--ok)">--</b></div>
        </div>

        <div class="center-card" style="margin:0;width:100%">
          <div style="display:flex;justify-content:space-between;align-items:center">
            <h2>Opt-In Local Web Search (SearXNG)</h2>
            <button class="pill-btn" id="searxToggle" onclick="toggleSearx()">Off (Air-Gapped)</button>
          </div>
          <p style="font-size:12.5px">Off by default. When enabled, Agent Mode gains a <code>web_search</code> tool (max 5 snippets/call) locked strictly to your local loopback SearXNG instance.</p>
          <div style="display:flex;gap:8px;align-items:center">
            <input class="ws-in" id="searxUrlInput" placeholder="http://127.0.0.1:8888" oninput="saveSearxUrl(this.value)">
          </div>
        </div>
      </div>
    </div>
  </div>
</div>

<div class="foot">
  <div class="fgrp">
    <span><span class="dot" id="fDot"></span><span id="fState">Online</span></span>
    <span>VRAM: <b id="fVram" style="color:var(--text)">--</b></span>
    <span><b id="fTemp" style="color:var(--text)">--</b></span>
    <span id="fPower" style="color:var(--muted)">--</span>
    <span style="color:var(--ok);font-weight:600" id="fProf">--</span>
  </div>
  <div class="fgrp">
    <span id="fSpeed">Ready</span>
    <span style="color:#a5b4fc;font-weight:600" id="fCpu">--</span>
    <button class="fbtn" id="fVramBtn" onclick="toggleVramLoad()">Free VRAM</button>
  </div>
</div>
<div class="lightbox" id="lightbox" onclick="if(event.target===this)closeLightbox()">
  <img id="lbImg" alt="Preview">
  <div class="lb-bar">
    <button class="pill-btn" onclick="lbCopyImage()">Copy Image</button>
    <button class="pill-btn" onclick="lbSaveImage()">Save PNG</button>
    <button class="pill-btn" onclick="closeLightbox()">Close (Esc)</button>
  </div>
</div>
<div class="lightbox" id="revOverlay" onclick="if(event.target===this)closeReviewModal()">
  <div class="rev-modal">
    <div class="rev-hdr">
      <b id="revTitle" style="font-size:14px">Review Changes</b>
      <div style="display:flex;gap:8px;align-items:center">
        <button class="pill-btn" id="revRevertBtn" style="display:none">Revert All Edits</button>
        <button class="pill-btn" onclick="closeReviewModal()">Close (Esc)</button>
      </div>
    </div>
    <div class="rev-body" id="revBody"></div>
  </div>
</div>
<div class="toast" id="toast"></div>

<script>
let CSRF = "__CSRF_TOKEN__";
const storeKey = "krater_studio_chats_v1";
let chats = [];
try { chats = JSON.parse(localStorage.getItem(storeKey) || "[]"); } catch(_) { chats = []; }
function sanitizeLoadedChats(list){
  (list || []).forEach(c => (c.messages || []).forEach(m => {
    if (m.live) {
      m.live = false;
      m.status = "";
      if (!m.text && !m.thinking) m.meta = "Interrupted — click Retry";
    }
  }));
  return list || [];
}
sanitizeLoadedChats(chats);

let curView = "chat";
let curId = chats[0]?.id || null;
let curModel = localStorage.getItem("krater_model") || "qwen4-128k";
let appMode = localStorage.getItem("krater_mode") || "chat";
let workspaceDir = localStorage.getItem("krater_workspace") || "";
let maxAgentSteps = parseInt(localStorage.getItem("krater_max_steps") ?? "250", 10);
if (Number.isNaN(maxAgentSteps)) maxAgentSteps = 250;
let thinkEffort = localStorage.getItem("krater_think_effort") || ((localStorage.getItem("krater_thinking") ?? "1") === "0" ? "none" : "high");
if (!["high", "low", "none"].includes(thinkEffort)) thinkEffort = "high";
let customSysPrompt = localStorage.getItem("krater_sys_prompt") || "";
let samplingTemp = localStorage.getItem("krater_temp") || "auto";
let pipelineMode = localStorage.getItem("krater_pipeline_mode") || "single";
let reviewPlanGate = (localStorage.getItem("krater_plan_gate") ?? "1") === "1";
let pipelineCfg = (() => {
  const def = {
    plan: {effort: "high", temp: "0.2"},
    build: {effort: "none", temp: "0.2"},
    review: {effort: "high", temp: "0.2"},
  };
  try {
    const saved = JSON.parse(localStorage.getItem("krater_pipeline_cfg") || "null");
    if (saved && saved.plan && saved.build && saved.review) {
      ["plan", "build", "review"].forEach(k => {
        if (!saved[k].effort) saved[k].effort = saved[k].think ? "high" : "none";
      });
      return saved;
    }
  } catch(_) {}
  return def;
})();
let searxEnabled = localStorage.getItem("krater_searx_on") === "1";
let searxUrl = localStorage.getItem("krater_searx_url") || "http://127.0.0.1:8888";
let webAccessEnabled = localStorage.getItem("krater_web_access") === "1";
let benchHistory = JSON.parse(localStorage.getItem("krater_bench_history_v1") || "[]");
let agentTools = [];
let webSearchTool = null;
let webTools = [];
let presets = ["qwen4-128k", "qwen4-256k", "qwen4-128k-busy"];
let pendingImgs = [];
let pendingDocs = [];
let securityPolicy = localStorage.getItem("krater_security_policy") || "auto";
if (!["review", "auto", "turbo"].includes(securityPolicy)) securityPolicy = "auto";
let jsonMode = localStorage.getItem("krater_json_mode") === "1";
let abortCtrl = null;
let pendingPlanGate = null;
let activeClientReqId = "";
let engineIsLoaded = false;
let renamingId = null;
let diskSyncTimer = null;
let wsAgentsMd = "";
let wsAgentsTimer = null;
let wsFilesCache = [];
let wsGitSummary = {is_git: false};
let acItems = [];
let acIndex = 0;

async function refreshCsrfToken() {
  try {
    const r = await fetch("/", {cache: "no-store"});
    if (!r.ok) return false;
    const html = await r.text();
    const m = html.match(/let CSRF = "([^"]+)"/);
    if (m && m[1]) { CSRF = m[1]; return true; }
  } catch (_) {}
  return false;
}

async function apiFetch(url, opts = {}) {
  const doReq = () => {
    const headers = Object.assign({"X-Krater-Token": CSRF}, opts.headers || {});
    return fetch(url, Object.assign({}, opts, {headers}));
  };
  let res = await doReq();
  if (res.status === 403) {
    const ok = await refreshCsrfToken();
    if (ok) res = await doReq();
  }
  return res;
}

let lbSrc = "";
function openLightbox(src){
  lbSrc = src;
  document.getElementById("lbImg").src = src;
  document.getElementById("lightbox").classList.add("open");
}
function closeLightbox(){
  document.getElementById("lightbox").classList.remove("open");
  lbSrc = "";
}
async function lbCopyImage(){
  if(!lbSrc) return;
  if(window.webkit?.messageHandlers?.kraterImage){
    window.webkit.messageHandlers.kraterImage.postMessage(JSON.stringify({action:"copy", dataUrl:lbSrc}));
    toast("Image copied to clipboard!");
    return;
  }
  try{
    const blob = await (await fetch(lbSrc)).blob();
    await navigator.clipboard.write([new ClipboardItem({[blob.type]: blob})]);
    toast("Image copied to clipboard!");
  }catch(_){toast("Copy not supported in this browser")}
}
function lbSaveImage(){
  if(!lbSrc) return;
  if(window.webkit?.messageHandlers?.kraterImage){
    window.webkit.messageHandlers.kraterImage.postMessage(JSON.stringify({action:"save", dataUrl:lbSrc}));
    return;
  }
  const a = document.createElement("a");
  a.href = lbSrc; a.download = "krater-image.png"; a.click();
}
function toast(m){const t=document.getElementById("toast");t.textContent=m;t.classList.add("show");setTimeout(()=>t.classList.remove("show"),2400)}
window.toast = toast;
function toggleSide(){document.getElementById("side").classList.toggle("collapsed")}
const IC_LOCK = `<svg class="ic" viewBox="0 0 24 24"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>`;
const IC_SHIELD = `<svg class="ic" viewBox="0 0 24 24"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>`;
const IC_TURBO = `<svg class="ic" viewBox="0 0 24 24"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>`;

function renderSecurityPolicy(){
  const btn = document.getElementById("secBtn");
  if(btn){
    if(securityPolicy === "review"){
      btn.innerHTML = `${IC_LOCK}<span>Request Review</span><span style="opacity:.6">▾</span>`;
      btn.style.color = "#c7d2fe";
    } else if(securityPolicy === "turbo"){
      btn.innerHTML = `${IC_TURBO}<span>Turbo</span><span style="opacity:.6">▾</span>`;
      btn.style.color = "#fcd34d";
    } else {
      btn.innerHTML = `${IC_SHIELD}<span>Auto</span><span style="opacity:.6">▾</span>`;
      btn.style.color = "#cbd5e1";
    }
  }
  ["review", "auto", "turbo"].forEach(k => {
    const o = document.getElementById("so_" + k);
    const c = document.getElementById("ck_" + k);
    if(o) o.classList.toggle("on", k === securityPolicy);
    if(c) c.textContent = k === securityPolicy ? "✓" : "";
  });
}
function toggleSecPop(e){
  if(e) e.stopPropagation();
  document.getElementById("secPop").classList.toggle("open");
}
function setSecurityPolicy(p){
  securityPolicy = p;
  localStorage.setItem("krater_security_policy", p);
  document.getElementById("secPop").classList.remove("open");
  renderSecurityPolicy();
  const labels = {review: "Request Review (Sandboxed + Ask)", auto: "Auto (Sandboxed + Smart Guard)", turbo: "Turbo (Unrestricted Host)"};
  toast("Policy: " + labels[p]);
}
document.addEventListener("click", e => {
  const wrap = document.getElementById("secWrap");
  const pop = document.getElementById("secPop");
  if(pop && pop.classList.contains("open") && wrap && !wrap.contains(e.target)){
    pop.classList.remove("open");
  }
});
function isRiskyCommand(cmd){
  return /(^|[\s;&|])(rm\s|sudo\s|git\s+(reset|clean|push|checkout\s+--)|chmod\s|chown\s|mv\s|dd\s|mkfs|kill|pkill|systemctl\s+(stop|disable|restart)|curl\s.*\|\s*(ba)?sh|wget\s.*\|\s*(ba)?sh)/i.test(cmd || "");
}
function askActionApproval(aiCard, title, detail, signal){
  return new Promise(resolve => {
    const slot = aiCard?.querySelector(".status-slot");
    if(!slot || signal?.aborted){ resolve(false); return; }
    slot.innerHTML = `<div class="approve-bar"><div style="color:#fcd34d;font-weight:600">${esc(title)}</div><code>${esc(detail)}</code><div class="approve-acts"><button class="send" id="apprAllow" style="padding:5px 12px">Allow</button><button class="pill-btn" id="apprDeny" style="padding:5px 12px">Deny</button></div></div>`;
    let settled = false;
    const cleanup = (val) => {
      if(settled) return;
      settled = true;
      slot.innerHTML = "";
      if(signal) signal.removeEventListener("abort", onAbort);
      resolve(val);
    };
    const onAbort = () => cleanup(false);
    if(signal) signal.addEventListener("abort", onAbort, {once: true});
    slot.querySelector("#apprAllow").onclick = () => cleanup(true);
    slot.querySelector("#apprDeny").onclick = () => cleanup(false);
    if(autoScroll) messagesEl.scrollTop = messagesEl.scrollHeight;
  });
}
function askUserQuestion(aiCard, question, options, signal){
  return new Promise(resolve => {
    const slot = aiCard?.querySelector(".status-slot");
    if(!slot || signal?.aborted){ resolve("(cancelled by user)"); return; }
    const optHtml = (Array.isArray(options) && options.length)
      ? `<div class="gate-opts">${options.slice(0, 6).map((o, i) => `<button class="gate-opt" data-opt="${i}"><span class="gate-num">${i + 1}</span><span>${esc(o)}</span></button>`).join("")}</div>`
      : "";
    slot.innerHTML = `<div class="gate-card" style="margin:4px 0"><div class="gate-hdr"><span>Question</span><span style="font-size:11px;color:var(--dim)">Waiting for your choice</span></div><div class="gate-sub">${esc(question)}</div>${optHtml}<div style="display:flex;gap:7px;align-items:center"><input class="gate-in" id="askUserIn" placeholder="Other..."><button class="send" id="askUserSend">Reply ↵</button></div></div>`;
    let settled = false;
    const cleanup = (val) => {
      if(settled) return;
      settled = true;
      slot.innerHTML = "";
      if(signal) signal.removeEventListener("abort", onAbort);
      resolve(val);
    };
    const onAbort = () => cleanup("(cancelled by user)");
    if(signal) signal.addEventListener("abort", onAbort, {once: true});
    slot.querySelectorAll(".gate-opt").forEach(btn => {
      btn.onclick = () => cleanup(options[Number(btn.dataset.opt)] || btn.textContent);
    });
    const inp = slot.querySelector("#askUserIn");
    const sendBtn = slot.querySelector("#askUserSend");
    const submit = () => {
      const v = inp.value.trim();
      if(!v){ inp.focus(); return; }
      cleanup(v);
    };
    sendBtn.onclick = submit;
    inp.addEventListener("keydown", e => { if(e.key === "Enter"){ e.preventDefault(); submit(); } });
    setTimeout(() => inp.focus(), 30);
    if(autoScroll) messagesEl.scrollTop = messagesEl.scrollHeight;
  });
}
function askPlanApproval(signal){
  return new Promise(resolve => {
    if(signal?.aborted){ resolve({action: "cancel", notes: ""}); return; }
    const card = document.createElement("div");
    card.className = "plan-gate";
    card.innerHTML = `<div class="pg-left"><div class="pg-ico"><svg class="ic" viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="9" y1="13" x2="15" y2="13"/><line x1="9" y1="17" x2="13" y2="17"/></svg></div><div class="pg-txt"><div class="pg-title">Implementation Plan</div><div class="pg-sub">Click Proceed to run Builder, or reply below with answers</div></div></div><div class="pg-acts"><button class="send" id="gateProceed">Proceed</button><button class="icon-pill" id="gateCancel" title="Stop after plan">×</button></div>`;
    messagesEl.appendChild(card);
    messagesEl.scrollTop = messagesEl.scrollHeight;
    const cbox = document.querySelector(".cbox");
    const prevPh = promptEl.placeholder;
    const prevSend = document.getElementById("sendBtn").textContent;
    if(cbox) cbox.classList.add("gate-active");
    promptEl.placeholder = "Answer Planner's questions or request changes (Enter to send to Builder, or click Proceed above)...";
    document.getElementById("sendBtn").textContent = "Reply ↵";
    let settled = false;
    const cleanup = (res) => {
      if(settled) return;
      settled = true;
      pendingPlanGate = null;
      card.remove();
      if(cbox) cbox.classList.remove("gate-active");
      promptEl.placeholder = prevPh;
      document.getElementById("sendBtn").textContent = prevSend;
      if(signal) signal.removeEventListener("abort", onAbort);
      resolve(res);
    };
    pendingPlanGate = {
      submitText: (txt) => {
        if(/^\/revise\b/i.test(txt)) cleanup({action: "revise", notes: txt.replace(/^\/revise\s*/i, "").trim()});
        else cleanup({action: "proceed", notes: txt});
      },
      cancel: () => cleanup({action: "cancel", notes: ""}),
    };
    const onAbort = () => cleanup({action: "cancel", notes: ""});
    if(signal) signal.addEventListener("abort", onAbort, {once: true});
    card.querySelector("#gateProceed").onclick = () => cleanup({action: "proceed", notes: promptEl.value.trim()});
    card.querySelector("#gateCancel").onclick = () => cleanup({action: "cancel", notes: ""});
  });
}
function syncCfgBtnState(){
  const hidden = document.getElementById("cfgBar").classList.contains("hidden");
  const active = !hidden || !!customSysPrompt || samplingTemp !== "auto" || pipelineMode !== "single" || jsonMode || webAccessEnabled;
  document.getElementById("cfgBtn").classList.toggle("on", active);
}
function renderWebAccess(){
  const lbl = document.getElementById("webBtnLbl");
  const wb = document.getElementById("webBtn");
  if(lbl) lbl.textContent = webAccessEnabled ? "Web: On" : "Web: Off";
  if(wb) wb.classList.toggle("on", webAccessEnabled);
  const hwb = document.getElementById("webHwToggle");
  if(hwb){
    hwb.textContent = webAccessEnabled ? "On (Reader + Visual)" : "Off (Air-Gapped)";
    hwb.classList.toggle("on", webAccessEnabled);
  }
  const ubb = document.getElementById("urlBarBtn");
  if(ubb) ubb.classList.toggle("on", webAccessEnabled && document.getElementById("urlBar")?.classList.contains("open"));
  syncCfgBtnState();
}
function toggleWebAccess(forceVal){
  webAccessEnabled = typeof forceVal === "boolean" ? forceVal : !webAccessEnabled;
  localStorage.setItem("krater_web_access", webAccessEnabled ? "1" : "0");
  renderWebAccess();
  toast(webAccessEnabled ? "Web Access enabled (URL reader + isolated visual browser)" : "Web Access disabled (Air-Gapped)");
}
function syncJsonBtn(){
  const jb = document.getElementById("jsonBtn");
  if(jb){
    jb.textContent = jsonMode ? "JSON: On" : "JSON: Off";
    jb.classList.toggle("on", jsonMode);
  }
  syncCfgBtnState();
}
function toggleJsonMode(){
  jsonMode = !jsonMode;
  localStorage.setItem("krater_json_mode", jsonMode ? "1" : "0");
  syncJsonBtn();
  toast(jsonMode ? "Grammar-constrained JSON output enabled (Chat mode)" : "JSON mode disabled");
}
async function answerNow(){
  if(!activeClientReqId) return;
  try{
    const r = await apiFetch("/api/answer-now", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({request_id: activeClientReqId}),
    });
    if(r.ok) toast("Ending thinking — writing answer now!");
  }catch(_){}
}
function toggleCfg(){
  document.getElementById("cfgBar").classList.toggle("hidden");
  syncCfgBtnState();
}
function saveSysPrompt(v){
  customSysPrompt = v;
  localStorage.setItem("krater_sys_prompt", v);
  syncCfgBtnState();
  updateCtxBadge();
}
function setTemp(val){
  samplingTemp = val;
  localStorage.setItem("krater_temp", val);
  ["auto","0.2","0.6","0.9"].forEach(k => {
    const id = "t_" + k.replace(".","");
    const el = document.getElementById(id);
    if(el) el.classList.toggle("on", k === val);
  });
  syncCfgBtnState();
}
const SVG_AGENT = `<svg class="ic" viewBox="0 0 24 24"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>`;
const SVG_PIPE = `<svg class="ic" viewBox="0 0 24 24"><circle cx="5" cy="12" r="2.5"/><circle cx="12" cy="12" r="2.5"/><circle cx="19" cy="12" r="2.5"/><line x1="7.5" y1="12" x2="9.5" y2="12"/><line x1="14.5" y1="12" x2="16.5" y2="12"/></svg>`;
function effortLabel(e){ return e === "high" ? "High" : (e === "low" ? "Low" : "Off"); }

function renderPipelineUi(){
  ["single", "plan-build", "plan-build-review"].forEach(k => {
    const el = document.getElementById("pm_" + k);
    if(el) el.classList.toggle("on", k === pipelineMode);
  });
  const grid = document.getElementById("pipeGrid");
  if(grid) grid.style.display = pipelineMode === "single" ? "none" : "flex";
  const pgb = document.getElementById("planGateBtn");
  if(pgb){
    pgb.style.display = pipelineMode === "single" ? "none" : "inline-flex";
    pgb.textContent = reviewPlanGate ? "Review Plan: On" : "Review Plan: Off";
    pgb.classList.toggle("on", reviewPlanGate);
  }
  const rev = document.getElementById("pipeReviewCard");
  if(rev) rev.style.display = pipelineMode === "plan-build-review" ? "flex" : "none";
  ["plan", "build", "review"].forEach(k => {
    const tb = document.getElementById(`ps_${k}_think`);
    const eff = pipelineCfg[k].effort || "high";
    if(tb){
      tb.textContent = `Think: ${effortLabel(eff)}`;
      tb.classList.toggle("on", eff !== "none");
    }
    const tmp = document.getElementById(`ps_${k}_temp`);
    if(tmp) tmp.textContent = `T:${pipelineCfg[k].temp}`;
  });
  const ma = document.getElementById("modeAgent");
  if(ma) ma.innerHTML = pipelineMode === "single" ? `${SVG_AGENT}<span>Agent</span>` : `${SVG_PIPE}<span>Pipeline</span>`;
  updateHeaderAndBars();
  syncCfgBtnState();
}
function setPipelineMode(m){
  pipelineMode = m;
  localStorage.setItem("krater_pipeline_mode", m);
  renderPipelineUi();
  if(m !== "single" && appMode !== "agent") setMode("agent");
  toast(m === "single" ? "Switched to Single Agent mode" : `Enabled Multi-Agent Pipeline (${m.replace(/-/g, " → ")})`);
}
function togglePlanGate(){
  reviewPlanGate = !reviewPlanGate;
  localStorage.setItem("krater_plan_gate", reviewPlanGate ? "1" : "0");
  renderPipelineUi();
  toast(reviewPlanGate ? "Pipeline will pause after Planner for your review & answers" : "Pipeline will auto-continue straight from Planner to Builder");
}
function cycleStageThink(stage){
  const order = ["high", "low", "none"];
  const cur = pipelineCfg[stage].effort || "high";
  pipelineCfg[stage].effort = order[(order.indexOf(cur) + 1) % order.length];
  localStorage.setItem("krater_pipeline_cfg", JSON.stringify(pipelineCfg));
  renderPipelineUi();
}
function cycleStageTemp(stage){
  const order = ["0.2", "0.6", "0.9", "auto"];
  const cur = pipelineCfg[stage].temp || "0.2";
  pipelineCfg[stage].temp = order[(order.indexOf(cur) + 1) % order.length];
  localStorage.setItem("krater_pipeline_cfg", JSON.stringify(pipelineCfg));
  renderPipelineUi();
}

function presetTag(m){
  if(m.includes("256k")) return ['256K','#a5b4fc'];
  if(m.includes("busy")) return ['Low VRAM','#94a3b8'];
  if(m.includes("uncensored")) return ['Uncensored','#f59e0b'];
  return ['Fastest','#34d399'];
}
function renderPresets(){
  const el=document.getElementById("presetList");el.innerHTML="";
  if(!presets.includes(curModel) && presets.length) curModel=presets[0];
  presets.forEach(m=>{
    const [tag,col]=presetTag(m);
    const b=document.createElement("button");
    b.className="pitem"+(m===curModel?" on":"");
    b.onclick=()=>selectModel(m);
    const s1=document.createElement("span");s1.textContent=m;
    s1.style.cssText="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin-right:6px";
    const s2=document.createElement("span");s2.className="ptag";s2.style.color=col;s2.textContent=tag;
    b.appendChild(s1);b.appendChild(s2);el.appendChild(b);
  });
  document.getElementById("subModel").textContent=curModel;
  const bm=document.getElementById("benchModel");if(bm) bm.textContent=curModel;
  updateCtxBadge();
}
function selectModel(m){
  curModel=m;localStorage.setItem("krater_model",m);renderPresets();
}
function syncThinkBtn(){
  const b = document.getElementById("thinkBtn");
  const isPipe = (curView === "chat" && appMode === "agent" && pipelineMode !== "single");
  const tw = document.getElementById("globalTempWrap");
  const th = document.getElementById("tempScopeHint");
  if(tw) tw.style.opacity = isPipe ? "0.55" : "1";
  if(th) th.style.display = isPipe ? "inline" : "none";
  if(isPipe){
    b.textContent = "Per-Stage";
    b.classList.add("on");
    b.title = `Specialist Pipeline active — each stage uses its own independent Think & Temp (click to edit in Params):\n• Planner: Think ${effortLabel(pipelineCfg.plan.effort)} (T:${pipelineCfg.plan.temp})\n• Builder: Think ${effortLabel(pipelineCfg.build.effort)} (T:${pipelineCfg.build.temp})` + (pipelineMode === "plan-build-review" ? `\n• Reviewer: Think ${effortLabel(pipelineCfg.review.effort)} (T:${pipelineCfg.review.temp})` : "");
    return;
  }
  b.textContent = `Think: ${effortLabel(thinkEffort)}`;
  b.classList.toggle("on", thinkEffort !== "none");
  b.title = "Click to cycle Thinking Effort:\n• High — Full deep reasoning (best for debugging, planning & complex code)\n• Low — Brief light reasoning (faster first answer, good for medium tasks)\n• Off — Direct instant replies (best for quick Q&A, edits, JSON & vision)";
}
function cycleThinkEffort(){
  if(curView === "chat" && appMode === "agent" && pipelineMode !== "single"){
    const cfg = document.getElementById("cfgBar");
    if(cfg.classList.contains("hidden")) toggleCfg();
    toast("Pipeline mode uses per-stage Think & Temp on the Planner / Builder / Reviewer cards");
    return;
  }
  const order = ["high", "low", "none"];
  thinkEffort = order[(order.indexOf(thinkEffort) + 1) % order.length];
  localStorage.setItem("krater_think_effort", thinkEffort);
  syncThinkBtn();
  toast(`Thinking effort: ${effortLabel(thinkEffort)}`);
}
function updateHeaderAndBars(){
  if(curView === "chat"){
    const agentLabel = pipelineMode === "single" ? "Coding Agent" : "Specialist Pipeline";
    document.getElementById("subTitle").textContent = appMode === "agent" ? agentLabel : "Chat";
    document.getElementById("wsBar").classList.toggle("hidden", appMode !== "agent");
  } else {
    document.getElementById("subTitle").textContent = curView === "agent" ? "OpenCode Hub" : "Hardware & Benchmarks";
    document.getElementById("wsBar").classList.add("hidden");
  }
  syncThinkBtn();
}
function setMode(m){
  appMode = m;
  localStorage.setItem("krater_mode", m);
  document.getElementById("modeChat").classList.toggle("on", m==="chat");
  document.getElementById("modeAgent").classList.toggle("on", m==="agent");
  promptEl.placeholder = m==="agent"
    ? "Give the local agent a coding task... (@ to mention files, /plan /review /test /learn)"
    : "Message local LLM... (@ to attach workspace files, / for commands, Ctrl+V image)";
  if(curView !== "chat") switchView("chat");
  else updateHeaderAndBars();
  renderMsgs();
}
async function refreshWorkspaceGitAndFiles(){
  const gBadge = document.getElementById("gitBadge");
  if(!workspaceDir){
    wsFilesCache = [];
    wsGitSummary = {is_git: false};
    if(gBadge) gBadge.style.display = "none";
    return;
  }
  try{
    const [fr, gr] = await Promise.all([
      apiFetch("/api/workspace-files?workspace=" + encodeURIComponent(workspaceDir)),
      apiFetch("/api/workspace-git?workspace=" + encodeURIComponent(workspaceDir)),
    ]);
    if(fr.ok){ const fd = await fr.json(); wsFilesCache = fd.files || []; }
    if(gr.ok){
      wsGitSummary = await gr.json();
      if(gBadge){
        if(wsGitSummary.is_git){
          gBadge.style.display = "inline-flex";
          const dirtyTxt = wsGitSummary.dirty ? ` · ${wsGitSummary.dirty}M` : " · clean";
          gBadge.textContent = `${wsGitSummary.branch}${dirtyTxt}`;
          gBadge.style.color = wsGitSummary.dirty ? "#fcd34d" : "#94a3b8";
        } else {
          gBadge.style.display = "none";
        }
      }
    }
  }catch(_){}
}
async function refreshWorkspaceAgentsMd(){
  const badge = document.getElementById("agentsMdBadge");
  refreshWorkspaceGitAndFiles();
  if(!workspaceDir){
    wsAgentsMd = "";
    if(badge) badge.style.display = "none";
    updateCtxBadge();
    return;
  }
  try{
    const r = await apiFetch("/api/workspace-instructions?workspace=" + encodeURIComponent(workspaceDir));
    if(r.ok){
      const d = await r.json();
      if(d.found && d.content){
        wsAgentsMd = d.content;
        if(badge){
          badge.style.display = "inline-block";
          badge.title = `Auto-loaded ${d.filename} (${d.chars} chars) from workspace root into Agent Mode`;
        }
        updateCtxBadge();
        return;
      }
    }
  }catch(_){}
  wsAgentsMd = "";
  if(badge) badge.style.display = "none";
  updateCtxBadge();
}
function saveWorkspace(v){
  workspaceDir = v.trim();
  localStorage.setItem("krater_workspace", workspaceDir);
  if(wsAgentsTimer) clearTimeout(wsAgentsTimer);
  wsAgentsTimer = setTimeout(refreshWorkspaceAgentsMd, 250);
}
function renderStepBtn(){
  const b = document.getElementById("stepBtn");
  b.textContent = maxAgentSteps === 0 ? "Steps: ∞" : `Steps: ${maxAgentSteps}`;
  b.classList.toggle("on", maxAgentSteps === 0);
}
function cycleMaxSteps(){
  const order = [250, 0, 80];
  const next = order[(order.indexOf(maxAgentSteps) + 1) % order.length];
  maxAgentSteps = next;
  localStorage.setItem("krater_max_steps", String(maxAgentSteps));
  renderStepBtn();
  toast(maxAgentSteps === 0 ? "Agent steps set to Unlimited (click Stop anytime)" : `Agent step limit set to ${maxAgentSteps}`);
}
function pickWorkspace(){
  if(window.webkit?.messageHandlers?.kraterFolder){
    window.webkit.messageHandlers.kraterFolder.postMessage("pick");
  } else {
    const p = prompt("Enter absolute workspace folder path:", workspaceDir);
    if(p !== null) window.kraterSetWorkspace(p);
  }
}
window.kraterSetWorkspace = function(folder){
  document.getElementById("wsInput").value = folder;
  saveWorkspace(folder);
  toast("Workspace set: " + folder);
};
function switchView(v){
  curView = v;
  ["chat","agent","hw"].forEach(k=>{
    document.getElementById("pane"+k[0].toUpperCase()+k.slice(1)).classList.toggle("hidden",k!==v);
    document.getElementById("nav"+k[0].toUpperCase()+k.slice(1)).classList.toggle("on",k===v);
  });
  updateHeaderAndBars();
}

// Global keyboard shortcuts
document.addEventListener("keydown", e => {
  if (e.key === "Escape") {
    if (document.getElementById("revOverlay").classList.contains("open")) {
      closeReviewModal();
      return;
    }
    if (document.getElementById("lightbox").classList.contains("open")) {
      closeLightbox();
      return;
    }
    if (abortCtrl) {
      stopGen();
      toast("Stopped generation");
      return;
    }
  }
  if ((e.ctrlKey || e.metaKey) && e.key === "/") {
    e.preventDefault();
    openHelpModal();
    return;
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "n") {
    e.preventDefault();
    newChat();
    return;
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "b") {
    e.preventDefault();
    toggleSide();
    return;
  }
  if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "a") {
    e.preventDefault();
    setMode(appMode === "agent" ? "chat" : "agent");
    return;
  }
  if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "a") {
    const active = document.activeElement;
    if (active && (active.tagName === "TEXTAREA" || active.tagName === "INPUT")) return;
    const chatPane = document.getElementById("paneChat");
    if (!chatPane.classList.contains("hidden")) {
      e.preventDefault();
      const msgs = document.getElementById("messages");
      const sel = window.getSelection();
      const range = document.createRange();
      range.selectNodeContents(msgs);
      sel.removeAllRanges();
      sel.addRange(range);
    }
  }
});

function updateCtxBadge(){
  const badge = document.getElementById("ctxBadge");
  if(!badge) return;
  const c = chats.find(x => x.id === curId);
  let chars = customSysPrompt ? customSysPrompt.length : 0;
  if(appMode === "agent" && wsAgentsMd) chars += wsAgentsMd.length;
  let imgs = 0;
  if(c && c.messages){
    c.messages.forEach(m => {
      chars += (m.text || "").length;
      if(m.images?.length) imgs += m.images.length;
      if(m.toolLogs?.length) m.toolLogs.forEach(t => { chars += (t.summary || "").length + 12; });
    });
  }
  const estToks = Math.round(chars / 3.8) + imgs * 1100;
  const lim = curModel.includes("256k") ? "256K" : "128K";
  const fmt = estToks >= 1000 ? `${(estToks/1000).toFixed(1)}K` : `${estToks}`;
  badge.textContent = `~${fmt} / ${lim}`;
}

function saveChats(){
  const clean = chats.slice(0, 60).map(c => ({
    ...c,
    messages: (c.messages || []).map(m => ({...m, live: false, status: ""}))
  }));
  // Try fast localStorage cache first; strip heavy base64 images ONLY from localStorage fallback if 5MB WebKit quota is exceeded
  try {
    localStorage.setItem(storeKey, JSON.stringify(clean));
  } catch (_) {
    try {
      const slim = clean.map(c => ({
        ...c,
        messages: c.messages.map(m => ({
          ...m,
          images: [],
          toolLogs: (m.toolLogs || []).map(t => ({...t, image: ""}))
        }))
      }));
      localStorage.setItem(storeKey, JSON.stringify(slim));
    } catch (__) {}
  }
  // Persist full conversations (including base64 pasted screenshots!) atomically on local disk via /api/chats
  if (diskSyncTimer) clearTimeout(diskSyncTimer);
  diskSyncTimer = setTimeout(() => {
    apiFetch("/api/chats", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({chats: clean})
    }).catch(() => {});
  }, 180);
  updateCtxBadge();
}

async function initChatsFromDisk(){
  try {
    const r = await apiFetch("/api/chats");
    if (!r.ok) return;
    const d = await r.json();
    if (Array.isArray(d.chats) && d.chats.length) {
      chats = sanitizeLoadedChats(d.chats);
      if (!chats.find(x => x.id === curId)) curId = chats[0]?.id || null;
      renderHist();
      renderMsgs();
      updateCtxBadge();
    } else if (chats.length) {
      // One-time seamless migration from WebKit localStorage to ~/.config/krater/chats.json
      saveChats();
    }
  } catch (_) {}
}

function getCur(){let c=chats.find(x=>x.id===curId);if(!c){c={id:String(Date.now()),title:"New Session",messages:[]};chats.unshift(c);curId=c.id;saveChats()}return c}
function newChat(){switchView("chat");const c={id:String(Date.now()),title:"New Session",messages:[]};chats.unshift(c);curId=c.id;saveChats();renderHist();renderMsgs();document.getElementById("prompt").focus()}
function delChat(id,e){e.stopPropagation();chats=chats.filter(x=>x.id!==id);if(curId===id)curId=chats[0]?.id||null;saveChats();renderHist();renderMsgs()}
function startRenameChat(id, e){
  e.stopPropagation();
  renamingId = id;
  renderHist();
}

function exportChatMd(){
  const c = chats.find(x => x.id === curId);
  if(!c || !c.messages?.length){ toast("Nothing to export in this session yet"); return; }
  const lines = [`# ${c.title}`, ``, `*Exported from Krater Studio · Preset: \`${curModel}\`*`, ``, `---`, ``];
  c.messages.forEach(m => {
    if(m.role === "user"){
      lines.push(`## User`, ``, m.text || "*(Image attachment)*", ``);
    } else {
      lines.push(`## Assistant (${m.model || curModel}${m.meta ? " · " + m.meta : ""})`, ``);
      if(m.toolLogs?.length){
        lines.push(`<details><summary>Agent Steps (${m.toolLogs.length})</summary>`, ``);
        m.toolLogs.forEach(t => lines.push(`- **${t.summary}**`));
        lines.push(``, `</details>`, ``);
      }
      lines.push(m.text || "", ``, `---`, ``);
    }
  });
  const md = lines.join("\n");
  const slug = (c.title || "krater-session").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "krater-session";
  const filename = `${slug}.md`;
  if(window.webkit?.messageHandlers?.kraterExport){
    window.webkit.messageHandlers.kraterExport.postMessage(JSON.stringify({filename, content: md}));
    return;
  }
  const blob = new Blob([md], {type: "text/markdown;charset=utf-8"});
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = filename; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
  toast("Exported " + filename);
}

function esc(s){return String(s||"").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;")}
function renderDiffHtml(diffTxt){
  return String(diffTxt || "").split("\n").map(ln => {
    if(ln.startsWith("+++") || ln.startsWith("---") || ln.startsWith("@@")) return `<span class="d-hunk">${esc(ln)}</span>`;
    if(ln.startsWith("+")) return `<span class="d-add">${esc(ln)}</span>`;
    if(ln.startsWith("-")) return `<span class="d-del">${esc(ln)}</span>`;
    return esc(ln);
  }).join("\n");
}
function inlineMd(s){
  return esc(s)
    .replace(/`([^`]+)`/g,"<code>$1</code>")
    .replace(/\*\*(.+?)\*\*/g,"<b>$1</b>")
    .replace(/~~(.+?)~~/g,"<s>$1</s>")
    .replace(/\*([^*\n]+)\*/g,"<i>$1</i>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,'<span style="color:#818cf8;text-decoration:underline" title="$2">$1</span>');
}
function renderBlocks(text){
  const lines=text.split("\n");
  let out="", i=0;
  while(i<lines.length){
    const line=lines[i];
    if(!line.trim()){i++;continue}
    if(/^---+$/.test(line.trim())){out+="<hr>";i++;continue}
    const hm=line.match(/^(#{1,3})\s+(.*)$/);
    if(hm){const lvl=hm[1].length;out+=`<h${lvl}>${inlineMd(hm[2])}</h${lvl}>`;i++;continue}
    if(line.trim().startsWith("|") && i+1<lines.length && /^\s*\|?[\s:-]+\|/.test(lines[i+1])){
      const parseRow=r=>r.trim().replace(/^\||\|$/g,"").split("|").map(c=>inlineMd(c.trim()));
      const hdr=parseRow(line);
      i+=2;
      let rows=[];
      while(i<lines.length && lines[i].trim().startsWith("|")){rows.push(parseRow(lines[i]));i++}
      out+=`<table><thead><tr>${hdr.map(c=>`<th>${c}</th>`).join("")}</tr></thead><tbody>${rows.map(r=>`<tr>${r.map(c=>`<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
      continue;
    }
    if(/^\s*[-*]\s+/.test(line)){
      let items=[];
      while(i<lines.length && /^\s*[-*]\s+/.test(lines[i])){
        let rawItem = lines[i].replace(/^\s*[-*]\s+/,"");
        if(/^\[[xX]\]\s+/.test(rawItem)){
          items.push(`<span style="color:var(--ok);margin-right:5px">✓</span>` + inlineMd(rawItem.replace(/^\[[xX]\]\s+/,"")));
        } else if(/^\[\s\]\s+/.test(rawItem)){
          items.push(`<span style="color:var(--dim);margin-right:5px">○</span>` + inlineMd(rawItem.replace(/^\[\s\]\s+/,"")));
        } else {
          items.push(inlineMd(rawItem));
        }
        i++;
      }
      out+=`<ul>${items.map(it=>`<li>${it}</li>`).join("")}</ul>`;
      continue;
    }
    if(/^\s*\d+\.\s+/.test(line)){
      let items=[];
      while(i<lines.length && /^\s*\d+\.\s+/.test(lines[i])){items.push(inlineMd(lines[i].replace(/^\s*\d+\.\s+/,"")));i++}
      out+=`<ol>${items.map(it=>`<li>${it}</li>`).join("")}</ol>`;
      continue;
    }
    if(line.startsWith("> ")){
      let q=[];
      while(i<lines.length && lines[i].startsWith("> ")){q.push(inlineMd(lines[i].slice(2)));i++}
      out+=`<blockquote>${q.join("<br>")}</blockquote>`;
      continue;
    }
    let para=[];
    while(i<lines.length && lines[i].trim() && !/^(#{1,3}\s|---+$|\s*[-*]\s+|\s*\d+\.\s+|>\s)/.test(lines[i])){
      if(lines[i].trim().startsWith("|") && i+1<lines.length && /^\s*\|?[\s:-]+\|/.test(lines[i+1])) break;
      para.push(inlineMd(lines[i]));i++;
    }
    if(para.length) out+=`<p>${para.join("<br>")}</p>`;
    else i++;
  }
  return out;
}
function renderMd(txt){
  // Auto-close unclosed streaming fenced code blocks so live code never flickers as Markdown headings
  const fenceCount = (txt.match(/```/g) || []).length;
  const safeTxt = fenceCount % 2 === 1 ? (txt + "\n```") : txt;
  const parts=safeTxt.split(/```(\w*)\n?([\s\S]*?)```/g);
  let out="";
  for(let i=0;i<parts.length;i++){
    if(i%3===0){
      if(parts[i]) out+=renderBlocks(parts[i]);
    } else if(i%3===1){
      const lang=parts[i]||"code", code=parts[i+1]||"";
      const cid="c"+Math.random().toString(36).slice(2,9);
      const codeBody = (lang.toLowerCase() === "diff" || lang.toLowerCase() === "patch") ? renderDiffHtml(code) : esc(code);
      out+=`<div class="codeblock"><div class="codehdr"><span>${esc(lang)}</span><div style="display:flex;gap:6px"><button class="fbtn" onclick="saveCode('${cid}','${esc(lang)}')">Save</button><button class="fbtn" onclick="copyCode('${cid}')">Copy</button></div></div><pre><code id="${cid}">${codeBody}</code></pre></div>`;
      i++;
    }
  }
  return out;
}
function copyCode(id){navigator.clipboard.writeText(document.getElementById(id).textContent);toast("Code copied!")}
function saveCode(id, lang){
  const content = document.getElementById(id)?.textContent || "";
  const extMap = {python:"py", py:"py", cpp:"cpp", "c++":"cpp", c:"c", rust:"rs", rs:"rs", go:"go", javascript:"js", js:"js", typescript:"ts", ts:"ts", json:"json", bash:"sh", sh:"sh", html:"html", css:"css", sql:"sql", yaml:"yml", md:"md"};
  const ext = extMap[(lang||"").toLowerCase()] || "txt";
  const filename = `snippet.${ext}`;
  if(window.webkit?.messageHandlers?.kraterExport){
    window.webkit.messageHandlers.kraterExport.postMessage(JSON.stringify({filename, content}));
    return;
  }
  const blob = new Blob([content], {type: "text/plain;charset=utf-8"});
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = filename; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
  toast("Saved " + filename);
}
function copyMsg(idx){
  const c=chats.find(x=>x.id===curId);
  if(c&&c.messages[idx]){navigator.clipboard.writeText(c.messages[idx].text||"");toast("Copied to clipboard!")}
}
function editUserMsg(idx){
  const c=chats.find(x=>x.id===curId);
  if(!c||!c.messages[idx]) return;
  if(abortCtrl){abortCtrl.abort();abortCtrl=null}
  const m=c.messages[idx];
  promptEl.value = m.text || "";
  promptEl.style.height="40px";
  promptEl.style.height=Math.min(promptEl.scrollHeight,180)+"px";
  pendingImgs = [...(m.images || [])];
  renderPendingImgs();
  c.messages = c.messages.slice(0, idx);
  saveChats();renderMsgs();
  promptEl.focus();
  toast("Loaded message into composer — edit and press Enter");
}
function forkChat(idx){
  const c=chats.find(x=>x.id===curId);
  if(!c) return;
  const cloned = JSON.parse(JSON.stringify(c.messages.slice(0, idx + 1)));
  const forked = {id: String(Date.now()), title: (c.title.replace(/ \(Fork\)$/,"") + " (Fork)").slice(0, 38), messages: cloned};
  chats.unshift(forked);curId=forked.id;saveChats();renderHist();renderMsgs();
  toast("Conversation forked!");
}
async function rateReply(idx, rating){
  const c=chats.find(x=>x.id===curId);
  if(!c||!c.messages[idx]) return;
  const m=c.messages[idx];
  m.rating = (m.rating === rating) ? null : rating;
  saveChats();renderMsgs();
  const prevUser = [...c.messages.slice(0, idx)].reverse().find(x=>x.role==="user");
  try{
    await apiFetch("/api/feedback", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        rating: m.rating || "cleared",
        model: m.model || curModel,
        meta: m.meta || "",
        prompt: (prevUser?.text || "").slice(0, 400),
        reply_preview: (m.text || "").slice(0, 400)
      })
    });
  }catch(_){}
  if(m.rating==="good") toast("Saved 👍 feedback locally");
  else if(m.rating==="bad") toast("Saved 👎 feedback locally");
}
function retryReply(idx){
  const c=chats.find(x=>x.id===curId);
  if(!c) return;
  if(abortCtrl){abortCtrl.abort();abortCtrl=null}
  c.messages = c.messages.slice(0, idx);
  saveChats();renderMsgs();
  runGeneration(c);
}

function togglePinChat(id, e){
  e.stopPropagation();
  const c = chats.find(x => x.id === id);
  if(!c) return;
  c.pinned = !c.pinned;
  saveChats();renderHist();
}
function renderHist(){
  const el=document.getElementById("hist");el.innerHTML="";
  const q=(document.getElementById("histSearch")?.value || "").trim().toLowerCase();
  const filtered = (q ? chats.filter(c => (c.title||"").toLowerCase().includes(q) || (c.messages||[]).some(m => (m.text||"").toLowerCase().includes(q))) : [...chats])
    .sort((a, b) => (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0));
  const cnt = document.getElementById("histCount");
  if(cnt) cnt.textContent = chats.length ? String(filtered.length) : "";
  filtered.forEach(c=>{
    const d=document.createElement("div");d.className="si"+(c.id===curId?" on":"");
    if(renamingId === c.id){
      const inp=document.createElement("input");
      inp.className="sren-in";
      inp.value=c.title;
      const finish=(commit)=>{
        if(commit && inp.value.trim()) c.title = inp.value.trim().slice(0, 48);
        renamingId = null;
        saveChats();renderHist();
      };
      inp.onkeydown=(ev)=>{
        if(ev.key==="Enter"){ev.preventDefault();finish(true)}
        else if(ev.key==="Escape"){ev.preventDefault();finish(false)}
      };
      inp.onblur=()=>finish(true);
      d.appendChild(inp);
      el.appendChild(d);
      setTimeout(()=>{inp.focus();inp.select()}, 10);
      return;
    }
    d.onclick=()=>{curId=c.id;switchView("chat");renderHist();renderMsgs();updateCtxBadge()};
    d.ondblclick=(ev)=>startRenameChat(c.id, ev);
    const sp=document.createElement("span");
    sp.style.cssText="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1";
    sp.textContent=(c.pinned ? "★ " : "") + c.title;
    if(c.pinned) sp.style.color="#c7d2fe";
    const acts=document.createElement("div");acts.className="sacts";
    const bPin=document.createElement("button");bPin.className="sbtn";bPin.textContent="★";bPin.title=c.pinned?"Unpin session":"Pin session";
    if(c.pinned) bPin.style.color="#a5b4fc";
    bPin.onclick=(ev)=>togglePinChat(c.id, ev);
    const bRen=document.createElement("button");bRen.className="sbtn";bRen.textContent="✎";bRen.title="Rename session";
    bRen.onclick=(ev)=>startRenameChat(c.id, ev);
    const bDel=document.createElement("button");bDel.className="sbtn del";bDel.textContent="×";bDel.title="Delete session";
    bDel.onclick=(ev)=>delChat(c.id,ev);
    acts.appendChild(bPin);acts.appendChild(bRen);acts.appendChild(bDel);
    d.appendChild(sp);d.appendChild(acts);el.appendChild(d);
  });
}

let autoScroll = true;
const messagesEl = document.getElementById("messages");
const scrollBtnEl = document.getElementById("scrollBtn");
function scrollToBottom(){
  autoScroll = true;
  messagesEl.scrollTop = messagesEl.scrollHeight;
  scrollBtnEl.classList.remove("show");
}
messagesEl.addEventListener("wheel", e => {
  if (e.deltaY < 0) {
    autoScroll = false;
    scrollBtnEl.classList.add("show");
  }
}, {passive: true});
messagesEl.addEventListener("scroll", () => {
  const dist = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight;
  if (dist <= 24) {
    autoScroll = true;
    scrollBtnEl.classList.remove("show");
  } else if (dist > 60) {
    autoScroll = false;
    scrollBtnEl.classList.add("show");
  }
}, {passive: true});

const IC_COPY = `<svg class="ic" viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>`;
const IC_RETRY = `<svg class="ic" viewBox="0 0 24 24"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>`;
const IC_FORK = `<svg class="ic" viewBox="0 0 24 24"><circle cx="12" cy="18" r="3"/><circle cx="6" cy="6" r="3"/><circle cx="18" cy="6" r="3"/><path d="M18 9v1a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V9"/><path d="M12 12v3"/></svg>`;
const IC_UP = `<svg class="ic" viewBox="0 0 24 24"><path d="M7 10v12"/><path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z"/></svg>`;
const IC_DOWN = `<svg class="ic" viewBox="0 0 24 24"><path d="M17 14V2"/><path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z"/></svg>`;
const IC_EDIT = `<svg class="ic" viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>`;

function buildAiCard(m, idx){
  const d=document.createElement("div");d.className="ma";
  const roleBadge = m.agentRole ? `<span class="role-tag ${esc(m.agentRoleClass||"")}">${esc(m.agentRole)}</span>` : "";
  d.innerHTML=`<div class="ameta"><span>${roleBadge}<b style="color:#a5b4fc">${esc(m.model||curModel)}</b> · Local</span><span class="ameta-r"><span class="speed"></span></span></div><div class="status-slot"></div><details class="think" style="display:none"><summary></summary><pre></pre></details><div class="plan-slot"></div><div class="tools-slot"></div><div class="abody"></div><div class="chg-slot"></div><div class="mactions" style="display:none"><button class="act-btn" onclick="copyMsg(${idx})" title="Copy response">${IC_COPY}Copy</button><button class="act-btn" onclick="retryReply(${idx})" title="Regenerate this response">${IC_RETRY}Retry</button><button class="act-btn" onclick="forkChat(${idx})" title="Fork conversation from here">${IC_FORK}Fork</button><button class="act-btn btn-revert" style="display:none" onclick="revertTurnEdits(${idx})" title="Revert all file edits made in this turn">${IC_RETRY}Revert Edits</button><button class="act-btn btn-good" onclick="rateReply(${idx},'good')" title="Good response">${IC_UP}</button><button class="act-btn btn-bad" onclick="rateReply(${idx},'bad')" title="Bad response">${IC_DOWN}</button></div>`;
  patchAiCard(d, m, idx);
  return d;
}
function toolIcon(name){
  if(name==="list_files") return `<svg class="ic" viewBox="0 0 24 24"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>`;
  if(name==="search_files") return `<svg class="ic" viewBox="0 0 24 24"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>`;
  if(name==="read_file") return `<svg class="ic" viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>`;
  if(name==="write_file" || name==="edit_file" || name==="multi_edit_file") return IC_EDIT;
  if(name==="update_plan") return `<svg class="ic" viewBox="0 0 24 24"><polyline points="9 11 12 14 22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>`;
  if(name==="ask_user") return `<svg class="ic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>`;
  if(name==="git_status" || name==="git_diff") return IC_FORK;
  if(name==="run_command") return SVG_AGENT;
  if(name==="web_search" || name==="fetch_webpage" || name==="inspect_webpage") return `<svg class="ic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>`;
  return `<svg class="ic" viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/></svg>`;
}
function summarizeTurnChanges(m){
  const files = new Map();
  (m.toolLogs || []).forEach(t => {
    if(t.ok && t.file && (t.name === "write_file" || t.name === "edit_file" || t.name === "multi_edit_file")){
      const prev = files.get(t.file) || {file: t.file, added: 0, removed: 0, diffs: []};
      prev.added += (t.added || 0);
      prev.removed += (t.removed || 0);
      if(t.diff) prev.diffs.push(t.diff);
      files.set(t.file, prev);
    }
  });
  let totalAdd = 0, totalRem = 0;
  files.forEach(v => { totalAdd += v.added; totalRem += v.removed; });
  return {count: files.size, added: totalAdd, removed: totalRem, list: Array.from(files.values())};
}
function closeReviewModal(){
  document.getElementById("revOverlay").classList.remove("open");
}
function openTurnReviewModal(idx){
  const c = chats.find(x => x.id === curId);
  const m = c?.messages?.[idx];
  if(!m) return;
  const chg = summarizeTurnChanges(m);
  document.getElementById("revTitle").textContent = `${chg.count} file${chg.count===1?'':'s'} changed (+${chg.added} -${chg.removed})`;
  const rBtn = document.getElementById("revRevertBtn");
  if(m.fileBackups?.length && !m.reverted){
    rBtn.style.display = "inline-flex";
    rBtn.onclick = () => { closeReviewModal(); revertTurnEdits(idx); };
  } else {
    rBtn.style.display = "none";
  }
  const body = document.getElementById("revBody");
  body.innerHTML = chg.list.map(f =>
    `<div class="rev-file"><div class="rev-fhdr"><span>${esc(f.file)}</span><span><span class="chg-add">+${f.added}</span> <span class="chg-del">-${f.removed}</span></span></div><pre>${renderDiffHtml(f.diffs.join("\n"))}</pre></div>`
  ).join("") || `<p style="color:var(--muted)">No diffs recorded.</p>`;
  document.getElementById("revOverlay").classList.add("open");
}
async function openWorkspaceGitModal(){
  await refreshWorkspaceGitAndFiles();
  document.getElementById("revTitle").textContent = `Workspace Git (${wsGitSummary.branch || "repo"} · ${wsGitSummary.dirty || 0} modified)`;
  document.getElementById("revRevertBtn").style.display = "none";
  const body = document.getElementById("revBody");
  const stHtml = wsGitSummary.status ? `<div class="rev-file"><div class="rev-fhdr"><span>git status --short</span></div><pre>${esc(wsGitSummary.status)}</pre></div>` : "";
  const dfHtml = wsGitSummary.diff ? `<div class="rev-file"><div class="rev-fhdr"><span>git diff HEAD</span></div><pre>${renderDiffHtml(wsGitSummary.diff)}</pre></div>` : `<p style="color:var(--muted);font-size:13px">Working tree is clean.</p>`;
  body.innerHTML = stHtml + dfHtml;
  document.getElementById("revOverlay").classList.add("open");
}
function formatToolBody(t){
  const shot = t.image ? `<img class="tshot" src="${esc(t.image)}" title="Click to inspect full webpage screenshot" onclick="openLightbox(this.src)">` : "";
  if(t.diff){
    const hdr = t.output ? `<div style="color:#94a3b8;margin-bottom:6px">${esc(t.output)}</div>` : "";
    return shot + hdr + renderDiffHtml(t.diff);
  }
  return shot + esc(t.output || "");
}
function patchAiCard(d, m, idx){
  d.querySelector(".speed").textContent=m.meta||"";
  const st=d.querySelector(".status-slot");
  if(m.live && m.status && !st.querySelector(".approve-bar")){
    st.innerHTML=`<div class="status-pill"><span class="pdot"></span>${esc(m.status)}</div>`;
  } else if(!m.live) {
    st.innerHTML="";
  }
  const pslot = d.querySelector(".plan-slot");
  if(pslot){
    if(m.planSteps && m.planSteps.length){
      const doneN = m.planSteps.filter(s => s.status === "done").length;
      const rows = m.planSteps.map(s => {
        const sym = s.status === "done" ? "✓" : (s.status === "in_progress" ? "•" : (s.status === "failed" ? "!" : ""));
        return `<div class="plan-step ${esc(s.status)}"><span class="p-ico ${esc(s.status)}">${sym}</span><span>${esc(s.title)}</span></div>`;
      }).join("");
      pslot.innerHTML = `<div class="plan-box"><div class="plan-hdr"><span>Task Plan</span><span>${doneN} / ${m.planSteps.length}</span></div>${rows}</div>`;
    } else {
      pslot.innerHTML = "";
    }
  }
  const det=d.querySelector("details.think");
  if(m.thinking){
    det.style.display="block";
    const sumNode = det.querySelector("summary");
    if(m.live && !m.text){
      sumNode.innerHTML = `<span>Thinking... (${esc(m.thinkSec||"0.0")}s)</span><button class="ans-now-btn" onclick="event.preventDefault();event.stopPropagation();answerNow()" title="End thinking now and immediately write the final answer">Answer Now →</button>`;
    } else {
      sumNode.textContent = `Thought${m.thinkSec?` for ${m.thinkSec}s`:""}`;
    }
    det.querySelector("pre").textContent=m.thinking;
    if(m.live && !m.text && !det.dataset.userToggled) det.open=true;
    if(!m.live && !det.dataset.userToggled) det.open=false;
  } else {
    det.style.display="none";
  }
  const tslot=d.querySelector(".tools-slot");
  if(m.toolLogs && m.toolLogs.length){
    let grp = tslot.querySelector("details.tgroup");
    if(!grp){
      tslot.innerHTML = `<details class="tgroup"><summary></summary><div class="tlist"></div></details>`;
      grp = tslot.querySelector("details.tgroup");
    }
    const last = m.toolLogs[m.toolLogs.length - 1];
    const running = m.toolLogs.some(t => t.running);
    const errCount = m.toolLogs.filter(t => t.ok === false).length;
    const dur = m.workSec ? ` for ${m.workSec}s` : "";
    const sumEl = grp.querySelector(":scope > summary");
    if(running){
      sumEl.innerHTML = `<span class="pdot"></span><span>Working (${m.toolLogs.length} ${m.toolLogs.length===1?'step':'steps'}) · ${esc(last.summary)}</span>`;
    } else {
      const errTxt = errCount ? ` · ${errCount} error${errCount>1?'s':''}` : "";
      sumEl.textContent = `Worked${dur} · ${m.toolLogs.length} ${m.toolLogs.length===1?'step':'steps'}${errTxt}`;
    }
    const tlist = grp.querySelector(".tlist");
    if(tlist.childElementCount !== m.toolLogs.length){
      tlist.innerHTML = m.toolLogs.map(t =>
        `<details class="tpill ${t.ok===false?'err':'ok'}"><summary><span>${toolIcon(t.name)} ${esc(t.summary)}</span><span style="font-size:10.5px;color:${t.ok===false?'#fca5a5':'#34d399'}">${t.running?'running...':(t.ok===false?'error':'done')}</span></summary><pre>${formatToolBody(t)}</pre></details>`
      ).join("");
    } else {
      const lastEl = tlist.lastElementChild;
      if(lastEl){
        lastEl.className = "tpill " + (last.ok===false ? "err" : "ok");
        lastEl.querySelector("summary").innerHTML = `<span>${toolIcon(last.name)} ${esc(last.summary)}</span><span style="font-size:10.5px;color:${last.ok===false?'#fca5a5':'#34d399'}">${last.running?'running...':(last.ok===false?'error':'done')}</span>`;
        lastEl.querySelector("pre").innerHTML = formatToolBody(last);
      }
    }
  } else {
    tslot.innerHTML = "";
  }
  const body=d.querySelector(".abody");
  body.innerHTML=m.text?renderMd(m.text):"";
  const cslot = d.querySelector(".chg-slot");
  if(cslot){
    const chg = summarizeTurnChanges(m);
    if(!m.live && chg.count > 0 && idx !== undefined){
      cslot.innerHTML = `<div class="chg-bar"><div class="chg-stats"><span>${chg.count} file${chg.count===1?'':'s'} changed</span><span class="chg-add">+${chg.added}</span><span class="chg-del">-${chg.removed}</span>${m.reverted?'<span style="color:var(--dim)">(Reverted)</span>':''}</div><button class="pill-btn" onclick="openTurnReviewModal(${idx})">${IC_EDIT}Review</button></div>`;
    } else {
      cslot.innerHTML = "";
    }
  }
  const acts=d.querySelector(".mactions");
  if(acts){
    acts.style.display=m.live?"none":"flex";
    const revBtn = acts.querySelector(".btn-revert");
    if(revBtn){
      const hasBackups = !!(m.fileBackups && m.fileBackups.length && !m.reverted);
      revBtn.style.display = hasBackups ? "inline-flex" : "none";
      if(m.reverted){
        revBtn.style.display = "inline-flex";
        revBtn.disabled = true;
        revBtn.textContent = "Reverted";
      }
    }
    acts.querySelector(".btn-good").classList.toggle("good", m.rating==="good");
    acts.querySelector(".btn-bad").classList.toggle("bad", m.rating==="bad");
  }
}

function quickPrompt(txt){
  promptEl.value = txt;
  promptEl.style.height="40px";
  promptEl.style.height=Math.min(promptEl.scrollHeight,180)+"px";
  promptEl.focus();
}

function renderMsgs(){
  const el=document.getElementById("messages");
  const c=chats.find(x=>x.id===curId);
  updateCtxBadge();
  if(!c||!c.messages.length){
    const chips = appMode === "agent"
      ? [
          ["Audit workspace", "Inspect the files in this workspace, summarize the architecture, and list the top 3 bugs or improvements worth making."],
          ["Run & fix tests", "Find and run the project's build/test suite, diagnose any warnings or failures, and fix them cleanly."],
          ["Optimize hot path", "Search this codebase for performance bottlenecks or thread-safety hazards and propose or implement targeted fixes."]
        ]
      : [
          ["C++20 Thread Pool", "Write a complete, self-contained C++20 thread pool with futures, graceful shutdown, and a short main() example."],
          ["Asyncio Debug", "A Linux asyncio service occasionally hangs on SIGTERM shutdown when workers are blocked on a queue. Explain the 3 most likely causes and show a clean fixed implementation."],
          ["Structured JSON", "Generate a valid JSON array of 10 Linux developer CLI tools with fields name, category, install_apt, and one_liner."]
        ];
    const chipHtml = chips.map(([lbl, p]) => `<button class="qchip" data-p="${esc(p)}" onclick="quickPrompt(this.dataset.p)">${esc(lbl)}</button>`).join("");
    el.innerHTML=`<div class="empty"><img src="/icon.svg" style="width:64px;height:64px"><h2>Krater Studio</h2><p>Running <b>${esc(curModel)}</b> natively on your AMD Radeon GPU with DFlash 2 speculative decoding, vision paste, and local coding tools.</p><div class="qchips">${chipHtml}</div></div>`;
    return;
  }
  el.innerHTML="";
  c.messages.forEach((m, idx)=>{
    if(m.role==="user"){
      const wrap=document.createElement("div");wrap.className="uwrap";
      const d=document.createElement("div");d.className="mu";d.textContent=m.text;
      (m.images||[]).forEach(src=>{
        const im=document.createElement("img");im.src=src;im.title="Click to inspect, copy, or save";
        im.onclick=()=>openLightbox(src);
        im.oncontextmenu=(e)=>{e.preventDefault();openLightbox(src)};
        d.appendChild(im);
      });
      if(m.docs?.length){
        const dr=document.createElement("div");dr.className="u-docs";
        m.docs.forEach(doc=>{
          const sp=document.createElement("span");sp.className="u-doc";
          sp.textContent=`${doc.filename} (${Math.max(1, Math.round((doc.chars||doc.text.length)/1000))}K)`;
          dr.appendChild(sp);
        });
        d.appendChild(dr);
      }
      const ua=document.createElement("div");ua.className="uacts";
      ua.innerHTML=`<button class="act-btn" onclick="editUserMsg(${idx})" title="Edit and resend from here">${IC_EDIT}Edit</button><button class="act-btn" onclick="copyMsg(${idx})" title="Copy prompt">${IC_COPY}Copy</button>`;
      wrap.appendChild(d);
      wrap.appendChild(ua);
      el.appendChild(wrap);
    } else {
      el.appendChild(buildAiCard(m, idx));
    }
  });
  el.scrollTop=el.scrollHeight;
}

async function handleFileUpload(file){
  if(!file) return;
  if(file.type.startsWith("image/")){
    const r=new FileReader();
    r.onload=()=>{pendingImgs.push(r.result);renderPendingImgs();toast("Image attached!")};
    r.readAsDataURL(file);
    return;
  }
  const r=new FileReader();
  r.onload=async ()=>{
    try{
      toast(`Reading ${file.name}...`);
      const res = await apiFetch("/api/extract-doc", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({filename: file.name, data_b64: r.result}),
      });
      const d = await res.json();
      if(d.ok){
        pendingDocs.push({filename: d.filename, text: d.text, chars: d.chars});
        renderPendingImgs();
        toast(`Attached ${d.filename} (${Math.max(1, Math.round(d.chars/1000))}K chars)`);
      } else {
        toast(d.error || `Could not read ${file.name}`);
      }
    }catch(err){
      toast("Attach failed: " + err.message);
    }
  };
  r.readAsDataURL(file);
}
function attachFiles(e){
  for(const f of (e.target.files || [])) handleFileUpload(f);
  e.target.value="";
}
window.kraterAttachImage = function(dataUrl){
  if(!dataUrl) return;
  pendingImgs.push(dataUrl);
  renderPendingImgs();
  toast("Screenshot pasted!");
};
const chatPaneEl = document.getElementById("paneChat");
chatPaneEl.addEventListener("dragover", e => { e.preventDefault(); });
chatPaneEl.addEventListener("drop", e => {
  e.preventDefault();
  for(const f of (e.dataTransfer?.files || [])) handleFileUpload(f);
});
function renderPendingImgs(){
  const el=document.getElementById("imgPrev");el.innerHTML="";
  pendingImgs.forEach((src,idx)=>{const im=document.createElement("img");im.src=src;im.title="Click to remove";im.onclick=()=>{pendingImgs.splice(idx,1);renderPendingImgs()};el.appendChild(im)});
  pendingDocs.forEach((doc,idx)=>{
    const pill=document.createElement("span");pill.className="doc-pill";
    pill.title="Click to remove attached document";
    pill.textContent=`${doc.filename} (${Math.max(1, Math.round(doc.chars/1000))}K) ×`;
    pill.onclick=()=>{pendingDocs.splice(idx,1);renderPendingImgs()};
    el.appendChild(pill);
  });
}
const SLASH_COMMANDS = [
  {cmd: "/web", desc: "Fetch a reference website URL as clean Markdown (/web <url>)"},
  {cmd: "/snap", desc: "Render & screenshot a website URL for Qwen4 vision + text (/snap <url>)"},
  {cmd: "/plan", desc: "Explore workspace and write a step-by-step plan (no edits)"},
  {cmd: "/review", desc: "Audit current Git diff for bugs, edge cases, and regressions"},
  {cmd: "/test", desc: "Run the workspace build/test suite and fix any failures"},
  {cmd: "/commit", desc: "Inspect git diff and craft a clean Git commit"},
  {cmd: "/learn", desc: "Append a reusable project rule to workspace AGENTS.md"},
  {cmd: "/compact", desc: "Summarize older turns to free context window"},
  {cmd: "/clear", desc: "Start a fresh conversation session"},
  {cmd: "/help", desc: "Show keyboard shortcuts and slash command reference"},
];
function toggleUrlBar(forceOpen){
  const bar = document.getElementById("urlBar");
  const open = typeof forceOpen === "boolean" ? forceOpen : !bar.classList.contains("open");
  bar.classList.toggle("open", open);
  renderWebAccess();
  if(open){
    const inp = document.getElementById("urlRefInput");
    inp.focus();
    inp.select();
  }
}
async function attachReferenceUrl(rawUrl, visual = false){
  const u = (rawUrl || "").trim();
  if(!u){ toast("Enter a website URL first"); return false; }
  if(!webAccessEnabled){
    toggleWebAccess(true);
  }
  const b1 = document.getElementById("urlReadBtn"), b2 = document.getElementById("urlSnapBtn");
  if(b1) b1.disabled = true;
  if(b2) b2.disabled = true;
  toast(visual ? `Rendering visual screenshot + text for ${u.slice(0, 42)}...` : `Reading ${u.slice(0, 42)}...`);
  try{
    const r = await apiFetch("/api/fetch-url", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({url: u, visual: !!visual, web_access: webAccessEnabled}),
    });
    const d = await r.json();
    if(!d.ok){
      toast(d.error || "Could not fetch URL");
      return false;
    }
    pendingDocs.push({filename: d.filename, text: d.text, chars: d.chars});
    if(d.image_data_url){
      pendingImgs.push(d.image_data_url);
    }
    renderPendingImgs();
    toast(d.image_data_url ? `Attached visual screenshot + text (${d.filename})` : `Attached ${d.filename} (${Math.max(1, Math.round(d.chars/1000))}K chars)`);
    return true;
  }catch(err){
    toast("URL fetch failed: " + err.message);
    return false;
  }finally{
    if(b1) b1.disabled = false;
    if(b2) b2.disabled = false;
  }
}
async function submitUrlBar(visual){
  const inp = document.getElementById("urlRefInput");
  const ok = await attachReferenceUrl(inp.value, visual);
  if(ok){
    inp.value = "";
    toggleUrlBar(false);
    promptEl.focus();
  }
}
document.getElementById("urlRefInput").addEventListener("keydown", e => {
  if(e.key === "Enter"){ e.preventDefault(); submitUrlBar(false); }
  else if(e.key === "Escape"){ e.preventDefault(); toggleUrlBar(false); promptEl.focus(); }
});
function openHelpModal(){
  document.getElementById("revTitle").textContent = "Krater Studio — Shortcuts & Commands";
  document.getElementById("revRevertBtn").style.display = "none";
  document.getElementById("revBody").innerHTML = `
    <div class="rev-file"><div class="rev-fhdr"><span>Keyboard Shortcuts</span></div><pre>Ctrl+N          Start new session
Ctrl+B          Toggle conversations sidebar
Ctrl+Shift+A    Switch between Chat and Coding Agent
Ctrl+/          Open this Shortcuts &amp; Commands sheet
Ctrl+V          Paste clipboard screenshot directly into chat
Esc             Close modal / Stop active generation</pre></div>
    <div class="rev-file"><div class="rev-fhdr"><span>Composer Mentions &amp; Slash Commands</span></div><pre>@filename       Fuzzy-search &amp; pin any workspace file into context
/web &lt;url&gt;      Fetch reference website URL as clean Markdown
/snap &lt;url&gt;     Render website screenshot (vision) + DOM text
/plan [task]    Read-only codebase exploration + live step checklist
/review         Audit uncommitted Git diff for bugs &amp; regressions
/test           Run build/test suite and fix any failures
/commit         Inspect git status/diff and create a clean commit
/learn &lt;rule&gt;   Save a persistent project rule to workspace AGENTS.md
/compact        Summarize older messages to free context tokens
/clear          Start a fresh session</pre></div>`;
  document.getElementById("revOverlay").classList.add("open");
}

const acPopEl = document.getElementById("acPop");
function hideAc(){ acItems = []; acIndex = 0; acPopEl.classList.remove("open"); acPopEl.innerHTML = ""; }
function renderAc(){
  if(!acItems.length){ hideAc(); return; }
  acPopEl.innerHTML = acItems.map((it, idx) =>
    `<div class="ac-item${idx===acIndex?' sel':''}" onmousedown="event.preventDefault();applyAcItem(${idx})"><b>${esc(it.label)}</b><span class="ac-sub">${esc(it.sub||"")}</span></div>`
  ).join("");
  acPopEl.classList.add("open");
}
async function attachWorkspaceFile(relPath){
  if(!workspaceDir || !relPath) return;
  try{
    const r = await apiFetch(`/api/workspace-read?workspace=${encodeURIComponent(workspaceDir)}&path=${encodeURIComponent(relPath)}`);
    const d = await r.json();
    if(d.ok){
      if(!pendingDocs.some(x => x.filename === d.filename)){
        pendingDocs.push({filename: d.filename, text: d.text, chars: d.chars});
        renderPendingImgs();
      }
      toast(`Pinned @${d.filename}`);
    } else {
      toast(d.error || "Could not pin file");
    }
  }catch(_){}
}
function applyAcItem(idx){
  const it = acItems[idx];
  if(!it) return;
  if(it.kind === "slash"){
    promptEl.value = it.label + " ";
    hideAc();
    promptEl.focus();
  } else if(it.kind === "file"){
    const val = promptEl.value;
    const pos = promptEl.selectionStart || val.length;
    const before = val.slice(0, pos);
    const after = val.slice(pos);
    const replaced = before.replace(/@[^\s@]*$/, "@" + it.label + " ");
    promptEl.value = replaced + after;
    hideAc();
    promptEl.focus();
    attachWorkspaceFile(it.label);
  }
}
function updateComposerAc(){
  const val = promptEl.value;
  const pos = promptEl.selectionStart || val.length;
  const before = val.slice(0, pos);
  if(val.startsWith("/") && !val.includes(" ") && !val.includes("\n")){
    const q = val.toLowerCase();
    acItems = SLASH_COMMANDS.filter(s => s.cmd.startsWith(q)).map(s => ({kind:"slash", label:s.cmd, sub:s.desc}));
    acIndex = 0;
    renderAc();
    return;
  }
  const fm = before.match(/(?:^|\s)@([^\s@]*)$/);
  if(fm && workspaceDir && wsFilesCache.length){
    const q = fm[1].toLowerCase();
    acItems = wsFilesCache.filter(f => f.toLowerCase().includes(q)).slice(0, 10).map(f => ({kind:"file", label:f, sub:"workspace file"}));
    acIndex = 0;
    renderAc();
    return;
  }
  hideAc();
}

const promptEl = document.getElementById("prompt");
promptEl.addEventListener("input", ()=>{
  promptEl.style.height="40px";
  promptEl.style.height=Math.min(promptEl.scrollHeight,180)+"px";
  updateComposerAc();
});
promptEl.addEventListener("paste",e=>{
  for(const it of (e.clipboardData?.items||[])){
    if(it.type.startsWith("image/")){const r=new FileReader();r.onload=()=>{pendingImgs.push(r.result);renderPendingImgs()};r.readAsDataURL(it.getAsFile())}
  }
});
promptEl.addEventListener("keydown",e=>{
  if(acPopEl.classList.contains("open") && acItems.length){
    if(e.key==="ArrowDown"){e.preventDefault();acIndex=(acIndex+1)%acItems.length;renderAc();return}
    if(e.key==="ArrowUp"){e.preventDefault();acIndex=(acIndex-1+acItems.length)%acItems.length;renderAc();return}
    if(e.key==="Tab" || (e.key==="Enter" && !e.shiftKey)){e.preventDefault();applyAcItem(acIndex);return}
    if(e.key==="Escape"){e.preventDefault();hideAc();return}
  }
  if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();sendMsg()}
});
function stopGen(){if(abortCtrl){abortCtrl.abort();abortCtrl=null}}

async function handleSlashCommand(raw){
  const parts = raw.trim().split(/\s+/);
  const cmd = parts[0].toLowerCase();
  const rest = raw.trim().slice(cmd.length).trim();
  if(cmd === "/help"){
    openHelpModal();
    return true;
  }
  if(cmd === "/web" || cmd === "/snap"){
    if(!rest){
      toggleUrlBar(true);
      return true;
    }
    const tokens = rest.split(/\s+/);
    const targetUrl = tokens[0];
    const extraPrompt = rest.slice(targetUrl.length).trim();
    if(!webAccessEnabled){
      document.getElementById("urlRefInput").value = targetUrl;
      toggleUrlBar(true);
      if(extraPrompt) promptEl.value = extraPrompt;
      toast("Web Access is Off (Air-Gapped) — click Read Text or Visual + Text above to enable & fetch");
      return !extraPrompt;
    }
    const ok = await attachReferenceUrl(targetUrl, cmd === "/snap");
    if(!ok || !extraPrompt){
      return true;
    }
    promptEl.value = extraPrompt;
    return false;
  }
  if(cmd === "/commit"){
    if(appMode !== "agent") setMode("agent");
    promptEl.value = `Inspect git_status and git_diff, verify no secrets or temporary debug files are included, and stage + commit the changes with a concise, accurate commit message.${rest ? " Hint: " + rest : ""}`;
    return false;
  }
  if(cmd === "/clear"){
    newChat();
    toast("Started fresh session");
    return true;
  }
  if(cmd === "/learn"){
    if(!workspaceDir){ toast("Set a Workspace folder first to use /learn"); return true; }
    if(!rest){ toast("Usage: /learn <rule to save in AGENTS.md>"); return true; }
    const r = await apiFetch("/api/workspace-learn", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({workspace: workspaceDir, note: rest}),
    });
    const d = await r.json();
    if(d.ok){
      await refreshWorkspaceAgentsMd();
      toast("Saved rule to AGENTS.md!");
    } else {
      toast(d.error || "Could not save rule");
    }
    return true;
  }
  if(cmd === "/compact"){
    const c = chats.find(x => x.id === curId);
    if(!c || c.messages.length < 4){ toast("Session is already compact"); return true; }
    const older = c.messages.slice(0, -2).map(m => `${m.role}: ${(m.text||"").slice(0, 260)}`).join("\n");
    c.messages = [
      {role: "user", text: "[Compacted earlier conversation context]\n" + older.slice(0, 6000)},
      ...c.messages.slice(-2),
    ];
    saveChats();renderMsgs();
    toast("Compacted earlier messages!");
    return true;
  }
  if(cmd === "/plan"){
    if(appMode !== "agent") setMode("agent");
    promptEl.value = `Inspect the workspace (read-only — do not edit files yet), call update_plan with concrete steps, and write a detailed implementation plan for: ${rest || "the current task."}`;
    return false;
  }
  if(cmd === "/review"){
    if(appMode !== "agent") setMode("agent");
    promptEl.value = `Use git_status and git_diff to review all uncommitted changes in this workspace. Identify any bugs, security issues, edge cases, or missing tests, and give a clear PASS or NEEDS FIXES summary.${rest ? " Focus on: " + rest : ""}`;
    return false;
  }
  if(cmd === "/test"){
    if(appMode !== "agent") setMode("agent");
    promptEl.value = `Find and run the workspace's build and test suite using run_command, diagnose any compiler warnings or test failures, fix them cleanly, and re-run to verify everything passes.${rest ? " Extra instructions: " + rest : ""}`;
    return false;
  }
  return false;
}

async function sendMsg(){
  hideAc();
  let text=promptEl.value.trim();
  // If paused at the Plan Review Gate, sending in the main composer answers Planner's questions and proceeds cleanly!
  if(pendingPlanGate){
    const gate = pendingPlanGate;
    promptEl.value="";promptEl.style.height="38px";
    gate.submitText(text);
    return;
  }
  if(!text&&!pendingImgs.length&&!pendingDocs.length) return;
  if(text.startsWith("/")){
    const handled = await handleSlashCommand(text);
    if(handled){ promptEl.value=""; promptEl.style.height="40px"; return; }
    text = promptEl.value.trim();
  }
  // "Send Now": if already streaming, abort the current response cleanly and immediately send the new prompt
  if(abortCtrl){
    abortCtrl.abort();
    abortCtrl=null;
    await new Promise(r=>setTimeout(r,40));
  }
  if(text && /https?:\/\/[^\s]+/i.test(text) && !webAccessEnabled && !pendingDocs.some(d => (d.filename||"").startsWith("web:"))){
    toast("Tip: URL detected while Web is Off (Air-Gapped) — toggle 'Web: On' in Params or click URL to let Qwen4 read it");
  }
  const c=getCur();
  if(!c.messages.length) c.title=(text||(pendingDocs[0]?.filename)||"Image chat").slice(0,38);
  c.messages.push({role:"user",text,images:[...pendingImgs],docs:[...pendingDocs]});
  promptEl.value="";promptEl.style.height="40px";pendingImgs=[];pendingDocs=[];renderPendingImgs();
  await runGeneration(c);
}

async function runGeneration(c){
  const isAgent = (appMode === "agent");
  if(isAgent && !workspaceDir){
    toast("Set a Workspace folder first to use Agent Mode!");
    return;
  }
  if(isAgent) await refreshWorkspaceAgentsMd();

  if(isAgent && pipelineMode !== "single"){
    await runSpecialistPipeline(c);
    return;
  }
  await runSingleTurn(c, {
    isAgent,
    effort: thinkEffort,
    tempOverride: samplingTemp,
    allowedTools: null,
    roleLabel: "",
    roleClass: "",
    customApiMsgs: null,
    sharedAbort: null,
  });
}

function detectThinkingLoop(text){
  if(!text || text.length < 2400) return false;
  const tail = text.slice(-4000);
  const lines = tail.split("\n").map(l => l.trim()).filter(l => l.length >= 24);
  if(lines.length >= 12){
    const last = lines[lines.length - 1];
    let streak = 0;
    for(let i = lines.length - 1; i >= 0; i--){
      if(lines[i] === last) streak++;
      else break;
    }
    if(streak >= 8) return true;
  }
  // Check for repeating 220-char block repeated 4+ times at the tail
  if(tail.length >= 1200){
    const seg = tail.slice(-220);
    let count = 0, pos = 0;
    while((pos = tail.indexOf(seg, pos)) !== -1){ count++; pos += 110; }
    if(count >= 4) return true;
  }
  return false;
}

async function runSpecialistPipeline(c){
  const lastUser = [...c.messages].reverse().find(m => m.role === "user");
  const taskText = (lastUser?.text || "").trim();
  const taskImgs = lastUser?.images || [];
  const agentsBlock = wsAgentsMd.trim() ? `\n\nWorkspace project instructions (AGENTS.md):\n${wsAgentsMd.trim()}` : "";
  const extraSys = customSysPrompt.trim() ? `\n\nAdditional user instructions:\n${customSysPrompt.trim()}` : "";

  const myCtrl = new AbortController();
  abortCtrl = myCtrl;
  document.getElementById("stopBtn").style.display = "inline-flex";
  document.getElementById("sendBtn").textContent = "Send ↵";

  try {
    // Stage 1: Planner (Read-Only exploration + concise implementation plan; loops if user clicks Revise Plan)
    const userContent = taskImgs.length
      ? [{type:"text", text: taskText || "Inspect this task."}, ...taskImgs.map(u=>({type:"image_url", image_url:{url:u}}))]
      : taskText;
    const webPlanHint = webAccessEnabled
      ? " (plus fetch_webpage / inspect_webpage — always read any reference URLs the user provided)"
      : "";
    const planSys = `You are Stage 1 (Planner) of Krater Studio's local multi-agent pipeline in workspace: ${workspaceDir}.
Your job is READ-ONLY exploration and planning. Use list_files, search_files, and read_file${webPlanHint} to inspect the codebase, then output a clear, concrete, numbered implementation plan naming the exact files to edit/create, the key changes, and the exact build/test commands to verify. If there are open questions or confirmations needed, list them clearly at the end — the user will review your plan and answer them before Builder starts.${agentsBlock}${extraSys}`;
    let planApiMsgs = [
      {role: "system", content: planSys},
      {role: "user", content: userContent},
    ];
    let planMsg = null;
    let userPlanNotes = "";
    while(true){
      planMsg = await runSingleTurn(c, {
        isAgent: true,
        effort: pipelineCfg.plan.effort || "high",
        tempOverride: pipelineCfg.plan.temp,
        allowedTools: ["list_files", "search_files", "read_file", "ask_user", "web_search", "fetch_webpage", "inspect_webpage"],
        roleLabel: "Planner",
        roleClass: "plan",
        customApiMsgs: planApiMsgs,
        sharedAbort: myCtrl,
      });
      if(myCtrl.signal.aborted || !planMsg || !planMsg.text.trim()) return;
      if(!reviewPlanGate) break;
      const gate = await askPlanApproval(myCtrl.signal);
      if(myCtrl.signal.aborted || gate.action === "cancel"){
        toast("Stopped after Planner — no files were modified");
        return;
      }
      if(gate.action === "revise"){
        c.messages.push({role: "user", text: `[Plan revision feedback]\n${gate.notes}`, images: [], docs: []});
        saveChats(); renderMsgs();
        planApiMsgs = [
          ...planApiMsgs,
          {role: "assistant", content: planMsg.text},
          {role: "user", content: `User feedback / answers to revise the plan:\n${gate.notes}\n\nUpdate the implementation plan accordingly.`},
        ];
        continue;
      }
      userPlanNotes = gate.notes || "";
      if(userPlanNotes){
        c.messages.push({role: "user", text: `[Approved plan with notes]\n${userPlanNotes}`, images: [], docs: []});
        saveChats(); renderMsgs();
      }
      break;
    }

    // Stage 2: Builder (Fresh context with user request + Planner's plan + user's answers; full edit/run tools)
    const buildSys = `You are Stage 2 (Builder) of Krater Studio's local multi-agent pipeline in workspace: ${workspaceDir}.
You have been handed an approved plan from the Planner. Call update_plan early and mark steps done as you complete them. Implement the changes cleanly using read_file, write_file, edit_file, multi_edit_file, and run_command. Use ask_user if you hit a blocker requiring user input. Run builds/tests to verify everything works, then summarize exactly what you changed and the test output.${agentsBlock}${extraSys}`;
    const userAnswersBlock = userPlanNotes ? `\n\n---\nUser's Answers & Adjustments:\n${userPlanNotes}` : "";
    const buildMsg = await runSingleTurn(c, {
      isAgent: true,
      effort: pipelineCfg.build.effort || "none",
      tempOverride: pipelineCfg.build.temp,
      allowedTools: null,
      roleLabel: "Builder",
      roleClass: "build",
      customApiMsgs: [
        {role: "system", content: buildSys},
        {role: "user", content: `Original user request:\n${taskText}\n\n---\nApproved Planner Blueprint:\n${planMsg.text}${userAnswersBlock}\n\nImplement this plan cleanly and verify with build/tests.`},
      ],
      sharedAbort: myCtrl,
    });
    if(myCtrl.signal.aborted || pipelineMode !== "plan-build-review" || !buildMsg) return;

    // Stage 3: Reviewer (Fresh context; audits changes & runs verification commands)
    const changedSummary = (buildMsg.toolLogs || []).map(t => `- ${t.summary}`).join("\n") || "(no tool edits recorded)";
    const reviewSys = `You are Stage 3 (Reviewer) of Krater Studio's local multi-agent pipeline in workspace: ${workspaceDir}.
Independently audit the Builder's work using git_status, git_diff, read_file, search_files, list_files, and run_command (tests, linters). Check for bugs, regressions, edge cases, or missed requirements. End your response with an explicit verdict: either **PASS** or **NEEDS FIXES** followed by the exact issues to fix.${agentsBlock}${extraSys}`;
    const reviewMsg = await runSingleTurn(c, {
      isAgent: true,
      effort: pipelineCfg.review.effort || "high",
      tempOverride: pipelineCfg.review.temp,
      allowedTools: ["list_files", "search_files", "read_file", "git_status", "git_diff", "run_command", "ask_user", "web_search", "fetch_webpage", "inspect_webpage"],
      roleLabel: "Reviewer",
      roleClass: "review",
      customApiMsgs: [
        {role: "system", content: reviewSys},
        {role: "user", content: `Original user request:\n${taskText}\n\n---\nBuilder's Summary:\n${buildMsg.text}\n\nBuilder Tool Actions:\n${changedSummary}\n\nAudit the implementation, run verification tests, and give your verdict.`},
      ],
      sharedAbort: myCtrl,
    });
    // Self-healing autofix pass: if Reviewer flags NEEDS FIXES, hand off to Builder for 1 targeted repair pass
    if(!myCtrl.signal.aborted && reviewMsg && /NEEDS\s+FIXES/i.test(reviewMsg.text || "")){
      await runSingleTurn(c, {
        isAgent: true,
        effort: pipelineCfg.build.effort || "low",
        tempOverride: pipelineCfg.build.temp,
        allowedTools: null,
        roleLabel: "Builder · Autofix",
        roleClass: "build",
        customApiMsgs: [
          {role: "system", content: buildSys},
          {role: "user", content: `Original user request:\n${taskText}\n\n---\nThe Reviewer flagged issues:\n${reviewMsg.text}\n\nFix every issue cleanly and re-run verification tests.`},
        ],
        sharedAbort: myCtrl,
      });
    }
  } finally {
    if(abortCtrl === myCtrl){
      abortCtrl = null;
      document.getElementById("stopBtn").style.display = "none";
      document.getElementById("sendBtn").textContent = "Send ↵";
    }
    saveChats();
  }
}

async function runSingleTurn(c, opts){
  const isAgent = !!opts.isAgent;
  const effort = opts.effort || thinkEffort;
  const tempVal = opts.tempOverride !== undefined ? opts.tempOverride : samplingTemp;
  const aiMsg={
    role:"assistant",
    model:curModel,
    agentRole:opts.roleLabel||"",
    agentRoleClass:opts.roleClass||"",
    text:"",
    thinking:"",
    meta:"",
    status:opts.roleLabel?`${opts.roleLabel}: Preparing...`:"Preparing...",
    live:true,
    thinkSec:null,
    workSec:null,
    rating:null,
    toolLogs:[]
  };
  c.messages.push(aiMsg);saveChats();renderHist();renderMsgs();
  autoScroll = true;
  scrollBtnEl.classList.remove("show");
  const msgsEl=document.getElementById("messages");
  const aiCard=msgsEl.lastElementChild;
  if(aiCard){
    const det=aiCard.querySelector("details.think");
    if(det) det.addEventListener("click",()=>{det.dataset.userToggled="1"});
  }
  let rafScheduled=false;
  const schedulePatch=()=>{
    if(rafScheduled) return;
    rafScheduled=true;
    requestAnimationFrame(()=>{
      rafScheduled=false;
      if(aiCard && aiCard.isConnected){
        patchAiCard(aiCard, aiMsg);
        if(autoScroll) msgsEl.scrollTop=msgsEl.scrollHeight;
      }
    });
  };

  let apiMsgs;
  if(opts.customApiMsgs){
    apiMsgs = opts.customApiMsgs.map(x => ({...x}));
  } else {
    apiMsgs = [];
    if(isAgent){
      const agentsBlock = wsAgentsMd.trim() ? `\n\nWorkspace project instructions (AGENTS.md):\n${wsAgentsMd.trim()}` : "";
      const extraSys = customSysPrompt.trim() ? `\n\nAdditional user instructions:\n${customSysPrompt.trim()}` : "";
      const webHint = webAccessEnabled ? ", fetch_webpage (read reference URLs as Markdown), inspect_webpage (render live webpage + visual screenshot for vision inspection)" : "";
      apiMsgs.push({
        role: "system",
        content: `You are Krater Studio's local autonomous coding agent working inside workspace: ${workspaceDir}.\nTools available: list_files, search_files, read_file, write_file, edit_file, multi_edit_file, update_plan, ask_user, git_status, git_diff, run_command${webHint}.\nFor multi-step tasks, call update_plan early and keep step statuses updated as you progress. Use ask_user whenever you need clarification or approval before major choices. Prefer multi_edit_file when making multiple edits in one file, verify changes with build/tests, and never modify files the user told you to leave untouched.${agentsBlock}${extraSys}`
      });
    } else if(customSysPrompt.trim()){
      apiMsgs.push({role: "system", content: customSysPrompt.trim()});
    }
    c.messages.slice(0,-1).forEach(m=>{
      const docPrefix = (m.role==="user" && m.docs?.length)
        ? m.docs.map(d => `[Attached document: ${d.filename}]\n${d.text}\n[End of ${d.filename}]`).join("\n\n") + "\n\n"
        : "";
      if(m.role==="user"&&m.images?.length){
        apiMsgs.push({role:"user",content:[{type:"text",text:docPrefix + (m.text||"Describe this image.")},...m.images.map(u=>({type:"image_url",image_url:{url:u}}))]});
      } else if(m.role==="assistant" && m.toolLogs?.length){
        const logSummary = m.toolLogs.slice(-40).map(t => `- ${t.summary}`).join("\n");
        const combined = (m.text || "").trim() + `\n\n[Completed tool actions in this turn:\n${logSummary}\n]`;
        apiMsgs.push({role:"assistant", content: combined.trim()});
      } else {
        apiMsgs.push({role:m.role,content:docPrefix + (m.text||"")});
      }
    });
  }

  const ownsCtrl = !opts.sharedAbort;
  const myCtrl = opts.sharedAbort || new AbortController();
  if(ownsCtrl){
    abortCtrl = myCtrl;
    document.getElementById("stopBtn").style.display="inline-flex";
    document.getElementById("sendBtn").textContent="Send ↵";
  }
  const t0=performance.now();
  let tFirst=null, tFirstAnswer=null, tThinkStart=null, totalToks=0, totalGenMs=0, thinkLoopAborted=false, autoSteered=false;
  let lastCachedToks=0, lastPromptToks=0, prefillProgressActive=false;

  const waitTimer = setInterval(()=>{
    if(!tFirst && aiMsg.live && !prefillProgressActive){
      const sec=((performance.now()-t0)/1000).toFixed(1);
      const prefix = opts.roleLabel ? `${opts.roleLabel}: ` : "";
      aiMsg.status = (!engineIsLoaded && sec > 1.5) ? `${prefix}Loading model into VRAM... (${sec}s)` : `${prefix}Starting... (${sec}s)`;
      schedulePatch();
    }
  }, 250);

  const MAX_STEPS = !isAgent ? 1 : (maxAgentSteps === 0 ? 10000 : maxAgentSteps);
  let hitStepLimit = false;
  let loopStopped = false;
  const recentToolSigs = [];
  try{
    for(let step=0; step<MAX_STEPS; step++){
      const body={model:curModel,messages:apiMsgs,stream:true,return_progress:true,stream_options:{include_usage:true},reasoning_effort:effort};
      if(effort === "none") body.chat_template_kwargs={enable_thinking:false};
      // Apply Qwen4 calibrated narrow GPU sampler defaults (top_p=0.95, top_k=20)
      if(curModel.toLowerCase().includes("qwen4")){
        body.top_p = 0.95;
        body.top_k = 20;
      }
      if(tempVal !== "auto"){
        const tv = parseFloat(tempVal);
        if(!Number.isNaN(tv)) body.temperature = tv;
      }
      let hasTools = false;
      if(isAgent && agentTools.length){
        let tset = [...agentTools];
        if(webAccessEnabled && webTools.length) tset.push(...webTools);
        if(searxEnabled && webSearchTool) tset.push(webSearchTool);
        if(opts.allowedTools){
          const allow = new Set(opts.allowedTools);
          tset = tset.filter(t => allow.has(t.function?.name));
        }
        if(tset.length){ body.tools = tset; hasTools = true; }
      }
      if(!hasTools && jsonMode){
        body.response_format = {type: "json_object"};
      }

      // Prevent hitting 128K context wall during huge multi-file agent runs by compacting very old tool outputs
      const totalChars = apiMsgs.reduce((acc, x) => acc + (typeof x.content === "string" ? x.content.length : 1000), 0);
      if (isAgent && totalChars > 320000) {
        const toolIndices = apiMsgs.map((x, idx) => x.role === "tool" ? idx : -1).filter(idx => idx >= 0);
        const keepRecent = new Set(toolIndices.slice(-8));
        for (const idx of toolIndices) {
          if (!keepRecent.has(idx) && typeof apiMsgs[idx].content === "string" && apiMsgs[idx].content.length > 600) {
            apiMsgs[idx].content = apiMsgs[idx].content.slice(0, 450) + "\n... [earlier tool output compacted to save context]";
          }
        }
      }

      const clientReqId = `kr_${c.id}_${Date.now()}_${step}`;
      activeClientReqId = clientReqId;
      const sessionKey = opts.roleLabel ? `kr_${c.id}_${opts.roleClass||'stage'}` : `kr_${c.id}`;
      const res=await apiFetch("/api/chat",{
        method:"POST",
        headers:{
          "Content-Type":"application/json",
          "X-Krater-Session": sessionKey,
          "X-Krater-Req-Id": clientReqId,
        },
        body:JSON.stringify(body),
        signal:myCtrl.signal
      });
      if(!res.ok){
        let detail = "HTTP " + res.status;
        try {
          const errTxt = await res.text();
          const ej = JSON.parse(errTxt);
          detail = ej.error?.message || ej.message || errTxt.slice(0, 200) || detail;
        } catch(_) {}
        if (res.status === 400 && /context|length|token|limit/i.test(detail)) {
          detail += " — Tip: click '+ New Session' or switch to a 256K preset.";
        }
        throw new Error(detail);
      }
      const reader=res.body.getReader(), dec=new TextDecoder();
      let buf="", stepText="", stepToks=0, stepChunks=0, stepFirst=null, stepLast=null;
      const tcMap={};

      while(true){
        const {value,done}=await reader.read();if(done) break;
        buf+=dec.decode(value,{stream:true});
        const lines=buf.split("\n");buf=lines.pop()||"";
        for(const line of lines){
          if(!line.startsWith("data: {")) continue;
          const j=JSON.parse(line.slice(6));
          if(j.prompt_progress && !tFirst){
            const pp = j.prompt_progress;
            if(pp.total > 0){
              prefillProgressActive = true;
              const pct = Math.min(100, Math.round((pp.processed / pp.total) * 100));
              const fmtK = n => n >= 1000 ? `${(n/1000).toFixed(1)}K` : String(n);
              const prefix = opts.roleLabel ? `${opts.roleLabel}: ` : "";
              aiMsg.status = `${prefix}Reading prompt · ${fmtK(pp.processed)} / ${fmtK(pp.total)} tok (${pct}%)`;
              schedulePatch();
            }
          }
          if(j.usage){
            if(j.usage.completion_tokens) stepToks = j.usage.completion_tokens;
            if(j.usage.prompt_tokens) lastPromptToks = j.usage.prompt_tokens;
            if(j.usage.prompt_tokens_details?.cached_tokens != null) lastCachedToks = j.usage.prompt_tokens_details.cached_tokens;
          }
          const d=j.choices?.[0]?.delta;
          if(d){
            const rc=d.reasoning_content||d.reasoning||"";
            const ct=d.content||"";
            if(rc||ct){
              const now=performance.now();
              if(!tFirst){ tFirst=now; engineIsLoaded=true; }
              if(!stepFirst) stepFirst=now;
              stepLast=now; stepChunks++; aiMsg.status="";
              if(rc){
                if(!tThinkStart) tThinkStart=now;
                aiMsg.thinking+=rc;
                aiMsg.thinkSec=((now-tThinkStart)/1000).toFixed(1);
                if(stepChunks % 24 === 0 && detectThinkingLoop(aiMsg.thinking)){
                  if(!autoSteered){
                    autoSteered = true;
                    answerNow();
                    toast("Detected repetitive thinking — steering engine to answer now");
                  } else if(aiMsg.thinking.length > 18000){
                    thinkLoopAborted = true;
                    aiMsg.text += `\n\n*Stopped repetitive thinking loop automatically — try switching Think to Low/Off or clicking Retry.*`;
                    try { await reader.cancel(); } catch(_) {}
                    break;
                  }
                }
              }
              if(ct){
                if(!tFirstAnswer) tFirstAnswer=now;
                stepText+=ct; aiMsg.text+=ct;
              }
              const dt=Math.max((now-stepFirst)/1000,0.05);
              const ttft=((tFirst-t0)/1000).toFixed(2);
              const tps=((stepToks||stepChunks)/dt).toFixed(0);
              aiMsg.meta=`${tps} tok/s · TTFT ${ttft}s`;
              document.getElementById("fSpeed").textContent=`${tps} tok/s`;
              document.getElementById("fSpeed").style.color="var(--ok)";
              schedulePatch();
            }
            if(d.tool_calls){
              const now=performance.now();
              if(!tFirst) tFirst=now;
              if(!stepFirst) stepFirst=now;
              stepLast=now;
              for(const tc of d.tool_calls){
                const idx=tc.index ?? 0;
                if(!tcMap[idx]) tcMap[idx]={id:tc.id||("call_"+step+"_"+idx),type:"function",function:{name:"",arguments:""}};
                if(tc.id) tcMap[idx].id=tc.id;
                if(tc.function?.name) tcMap[idx].function.name+=tc.function.name;
                if(tc.function?.arguments) tcMap[idx].function.arguments+=tc.function.arguments;
              }
            }
          }
        }
        if(thinkLoopAborted) break;
      }
      const stepFinalToks = stepToks || stepChunks;
      totalToks += stepFinalToks;
      if(stepFirst) totalGenMs += Math.max((stepLast||performance.now())-stepFirst, 10);
      if(thinkLoopAborted) break;

      const calls = Object.keys(tcMap).sort((a,b)=>Number(a)-Number(b)).map(k=>tcMap[k]).filter(x=>x.function.name);
      if(!calls.length) break;

      apiMsgs.push({role:"assistant", content:stepText || null, tool_calls:calls});
      if(stepText && !aiMsg.text.endsWith("\n")) aiMsg.text += "\n\n";

      for(const tc of calls){
        let parsedArgs={};
        try{parsedArgs = tc.function.arguments ? JSON.parse(tc.function.arguments) : {};}catch(_){}
        // Runaway-loop protection: stop automatically if the exact same tool+args repeats 3x in a row
        const sig = tc.function.name + "::" + JSON.stringify(parsedArgs);
        recentToolSigs.push(sig);
        if(recentToolSigs.length >= 3 && recentToolSigs.slice(-3).every(s => s === sig)){
          loopStopped = true;
          aiMsg.text += `\n\n⚠️ *Stopped runaway loop: agent repeated \`${tc.function.name}\` 3× with identical arguments.*`;
          break;
        }
        // Interactive ask_user tool: pause cleanly and present clickable choices + reply input
        if(tc.function.name === "ask_user"){
          const qText = String(parsedArgs.question || "Please clarify how you want to proceed:");
          const qOpts = Array.isArray(parsedArgs.options) ? parsedArgs.options : [];
          const logEntry = {name:"ask_user", summary:`Asked: ${qText.slice(0, 56)}`, output:"", diff:"", ok:true, running:true};
          aiMsg.toolLogs.push(logEntry);
          schedulePatch();
          const ans = await askUserQuestion(aiCard, qText, qOpts, myCtrl.signal);
          logEntry.running = false;
          logEntry.output = `Question: ${qText}\nUser answer: ${ans}`;
          logEntry.summary = `User answered: ${String(ans).slice(0, 48)}`;
          schedulePatch();
          apiMsgs.push({role:"tool", tool_call_id:tc.id, content:`User answer: ${ans}`});
          if(myCtrl.signal.aborted) break;
          continue;
        }
        // Security Policy Enforcement: Request Review (sandbox + ask on edits/shell), Auto (sandbox + ask on risky shell), Turbo (unrestricted)
        const useSandbox = securityPolicy !== "turbo";
        if(tc.function.name === "run_command"){
          const cmdStr = String(parsedArgs.command || "");
          const needsApproval = securityPolicy === "review" || (securityPolicy === "auto" && isRiskyCommand(cmdStr));
          if(needsApproval){
            const allowed = await askActionApproval(aiCard, useSandbox ? "Approve sandboxed command?" : "Approve shell command?", cmdStr, myCtrl.signal);
            if(!allowed){
              const deniedEntry = {name:tc.function.name, summary:`Denied \`${cmdStr.slice(0,44)}\``, output:"Command denied by user.", diff:"", ok:false, running:false};
              aiMsg.toolLogs.push(deniedEntry);
              schedulePatch();
              apiMsgs.push({role:"tool", tool_call_id:tc.id, content:"Error: user denied execution of this shell command. Choose a safer approach or ask the user."});
              continue;
            }
          }
        } else if(securityPolicy === "review" && (tc.function.name === "write_file" || tc.function.name === "edit_file" || tc.function.name === "multi_edit_file")){
          const targetPath = String(parsedArgs.path || "");
          const allowed = await askActionApproval(aiCard, `Approve ${tc.function.name}?`, targetPath, myCtrl.signal);
          if(!allowed){
            const deniedEntry = {name:tc.function.name, summary:`Denied ${tc.function.name} ${targetPath}`, output:"File modification denied by user.", diff:"", ok:false, running:false};
            aiMsg.toolLogs.push(deniedEntry);
            schedulePatch();
            apiMsgs.push({role:"tool", tool_call_id:tc.id, content:"Error: user denied modifying this file."});
            continue;
          }
        }
        const logEntry={name:tc.function.name, summary:`Running ${tc.function.name}...`, output:"", diff:"", ok:true, running:true};
        aiMsg.toolLogs.push(logEntry);
        aiMsg.status=`Agent step ${step+1}: ${tc.function.name}...`;
        schedulePatch();

        const tr = await apiFetch("/api/tool", {
          method: "POST",
          headers: {"Content-Type":"application/json"},
          body: JSON.stringify({
            workspace: workspaceDir,
            name: tc.function.name,
            arguments: parsedArgs,
            searx_url: searxEnabled ? searxUrl : "",
            sandbox: useSandbox,
            web_access: webAccessEnabled,
          }),
          signal: myCtrl.signal,
        });
        const tj = await tr.json();
        logEntry.ok = !!tj.ok;
        logEntry.summary = tj.summary || tc.function.name;
        logEntry.output = tj.output || "";
        logEntry.diff = tj.diff || "";
        logEntry.image = tj.image_data_url || "";
        logEntry.file = tj.file || "";
        logEntry.added = tj.added || 0;
        logEntry.removed = tj.removed || 0;
        logEntry.running = false;
        if(tj.ok && Array.isArray(tj.plan)){
          aiMsg.planSteps = tj.plan;
        }
        // Record first snapshot per file in this turn so 1-click Revert Edits restores exact pre-turn state
        if(tj.ok && tj.backup && tj.backup.path){
          if(!aiMsg.fileBackups) aiMsg.fileBackups = [];
          aiMsg.workspaceAtRun = workspaceDir;
          if(!aiMsg.fileBackups.some(b => b.path === tj.backup.path)){
            aiMsg.fileBackups.push(tj.backup);
          }
        }
        schedulePatch();

        const toolContent = tj.diff ? `${tj.output || ""}\n${tj.diff}` : (tj.output || "");
        apiMsgs.push({role:"tool", tool_call_id:tc.id, content:toolContent});
        if(tj.ok && tj.image_data_url){
          apiMsgs.push({
            role: "user",
            content: [
              {type: "text", text: `[Visual webpage screenshot rendered from ${parsedArgs.url || tc.function.name} — inspect layout, text, and UI elements]`},
              {type: "image_url", image_url: {url: tj.image_data_url}},
            ],
          });
        }
      }
      if(loopStopped) break;
      aiMsg.status = `Thinking (step ${step+2})...`;
      schedulePatch();
      if(maxAgentSteps > 0 && step === MAX_STEPS - 1) hitStepLimit = true;
    }
    if(hitStepLimit){
      aiMsg.text += `\n\n*(Reached ${MAX_STEPS}-step safety limit — send **Continue** or switch Steps to **∞** in the Workspace bar to keep going!)*`;
    }

    if(tFirst){
      const dt=Math.max(totalGenMs/1000,0.02);
      const ttft=((tFirst-t0)/1000).toFixed(2);
      const tps=totalToks>1?((totalToks-1)/dt).toFixed(1):(totalToks/dt).toFixed(1);
      const stepNote = aiMsg.toolLogs.length ? ` · ${aiMsg.toolLogs.length} tools` : "";
      const cachePct = (lastPromptToks > 64 && lastCachedToks > 0) ? Math.round((lastCachedToks / lastPromptToks) * 100) : 0;
      const cacheNote = cachePct >= 10 ? ` · ${cachePct}% cached` : "";
      const ansNote = (tFirstAnswer && tThinkStart && (tFirstAnswer - tFirst) > 350) ? ` · Answer ${((tFirstAnswer - t0)/1000).toFixed(1)}s` : "";
      aiMsg.meta=`${tps} tok/s · ${totalToks} tok${stepNote}${cacheNote} · TTFT ${ttft}s${ansNote}`;
      document.getElementById("fSpeed").textContent=`${tps} tok/s`;
      document.getElementById("fSpeed").style.color="var(--ok)";
    }
  }catch(err){
    if(err.name==="AbortError"){if(!aiMsg.text && !aiMsg.thinking && !aiMsg.toolLogs.length) aiMsg.meta="Stopped"}
    else aiMsg.text+=`\n[Error: ${err.message}]`;
  }finally{
    clearInterval(waitTimer);
    activeClientReqId = "";
    aiMsg.live=false;aiMsg.status="";
    aiMsg.workSec=((performance.now()-t0)/1000).toFixed(1);
    if(ownsCtrl && abortCtrl===myCtrl){
      abortCtrl=null;
      document.getElementById("stopBtn").style.display="none";
      document.getElementById("sendBtn").textContent="Send ↵";
    }
    saveChats();
    if(isAgent) refreshWorkspaceGitAndFiles();
    const myIdx = c.messages.indexOf(aiMsg);
    if(aiCard && aiCard.isConnected) patchAiCard(aiCard, aiMsg, myIdx);
    else renderMsgs();
  }
  return aiMsg;
}

async function freeVram(){toast("Unloading model from VRAM...");const r=await apiFetch("/api/unload",{method:"POST"});toast(r.ok?"VRAM freed!":"Could not unload");pollStatus()}
async function warmLoadModel(){
  toast(`Warming ${curModel} into VRAM...`);
  const r = await apiFetch("/api/load", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({model:curModel})});
  toast(r.ok ? `${curModel} loaded into VRAM!` : "Could not warm load model");
  pollStatus();
}
function toggleVramLoad(){
  if(engineIsLoaded) freeVram();
  else warmLoadModel();
}
async function openAgentWindow(){const r=await apiFetch("/api/open-agent",{method:"POST"});toast(r.ok?"Opened OpenCode Agent window":"OpenCode is not installed")}
async function svcAction(act){toast(act==="restart"?"Restarting services...":"Stopping services...");await apiFetch("/api/service?action="+encodeURIComponent(act),{method:"POST"});setTimeout(pollStatus,1500)}
async function copyPw(){
  const r=await apiFetch("/api/opencode-token",{method:"POST"});
  if(!r.ok){toast("No OpenCode password configured");return}
  const d=await r.json();
  if(d.password){navigator.clipboard.writeText(d.password);toast("Copied OpenCode password (user: opencode)")}
  else toast("No OpenCode password found");
}
async function loadModels(){
  try{
    const r=await apiFetch("/api/models");
    if(r.ok){const d=await r.json();if(d.models?.length){presets=d.models;renderPresets()}}
  }catch(_){}
}
async function pollStatus(){
  try{
    const r=await apiFetch("/api/status");if(!r.ok) return;
    const d=await r.json();
    engineIsLoaded = !!d.engine_loaded;
    const dot = document.getElementById("fDot");
    dot.classList.toggle("off", !d.krater_active);
    dot.classList.toggle("standby", !!d.krater_active && !d.engine_loaded);
    document.getElementById("fState").textContent = !d.krater_active ? "Stopped" : (d.engine_loading ? "Loading..." : (d.engine_loaded ? "Loaded" : "Standby"));
    const fvBtn = document.getElementById("fVramBtn");
    if(fvBtn) fvBtn.textContent = d.engine_loaded ? "Free VRAM" : "Warm Load";
    const vtxt=`${d.vram_used_gib} / ${d.vram_total_gib} GiB`;
    document.getElementById("fVram").textContent=vtxt;
    document.getElementById("hwVram").textContent=vtxt;
    document.getElementById("hwFill").style.width=d.vram_total_gib?`${Math.min(100,(d.vram_used_gib/d.vram_total_gib)*100)}%`:"0%";
    document.getElementById("fTemp").textContent=`${d.temp_c??"--"}°C`;
    document.getElementById("fPower").textContent=d.power_w!=null?`${d.power_w} W`:"";
    document.getElementById("fProf").textContent=d.gpu_profile;
    document.getElementById("fCpu").textContent=d.cpu_governor;
    const jTxt = d.junction_c!=null ? ` (${d.junction_c}°C hotspot)` : "";
    const pTxt = d.power_w!=null ? ` · ${d.power_w} W` : "";
    document.getElementById("hwGpu").textContent=`${d.temp_c??"--"}°C${jTxt}${pTxt}`;
    const clkTxt = d.sclk_mhz!=null ? `${d.sclk_mhz} MHz` : "--";
    const busyTxt = d.gpu_busy_pct!=null ? ` · ${d.gpu_busy_pct}% load` : "";
    document.getElementById("hwClk").textContent=`${clkTxt}${busyTxt} · ${d.gpu_profile}`;
    document.getElementById("hwCpu").textContent=d.cpu_governor;
    document.getElementById("hwKrater").textContent=d.krater_active?"● Online":"● Stopped";
    document.getElementById("hwOc").textContent=d.opencode_active?"● Online":"● Not running";
    document.getElementById("agentSt").textContent=d.opencode_active?"● Online":"● Not running";
    const hwb = document.getElementById("hwBrowser");
    if(hwb){
      hwb.textContent = d.headless_browser ? `● Ready (${d.headless_browser} · zero-cookie temp profile)` : "● Text Reader Only (install Chromium/Brave for screenshots)";
      hwb.style.color = d.headless_browser ? "var(--ok)" : "var(--muted)";
    }
  }catch(_){}
}
function renderSearx(){
  const b=document.getElementById("searxToggle");
  if(!b) return;
  b.textContent = searxEnabled ? "On (Local SearXNG)" : "Off (Air-Gapped)";
  b.classList.toggle("on", searxEnabled);
  document.getElementById("searxUrlInput").value = searxUrl;
}
function toggleSearx(){
  searxEnabled = !searxEnabled;
  localStorage.setItem("krater_searx_on", searxEnabled ? "1" : "0");
  renderSearx();
  toast(searxEnabled ? "Local SearXNG web_search enabled for Agent Mode" : "Local web_search disabled (air-gapped)");
}
function saveSearxUrl(v){searxUrl = v.trim(); localStorage.setItem("krater_searx_url", searxUrl);}

function clearBenchBoard(){
  benchHistory = [];
  localStorage.removeItem("krater_bench_history_v1");
  document.getElementById("benchOut").style.display = "none";
  renderBenchBoard();
  toast("Cleared benchmark leaderboard");
}
function renderBenchBoard(){
  const el=document.getElementById("benchBoard");
  if(!el) return;
  if(!benchHistory.length){
    el.innerHTML=`<p style="font-size:12px;color:var(--dim)">No benchmark runs recorded yet. Click <b>Quick Bench</b> (~15s) or <b>Full 25K Bench</b> (~60s).</p>`;
    return;
  }
  const rows = benchHistory.slice(0, 12).map(r =>
    `<tr><td><b>${esc(r.model)}</b></td><td>${esc(r.mode)}</td><td style="color:var(--ok);font-weight:700">${esc(r.write_avg)}</td><td>${esc(r.read_tps)}</td><td>${esc(r.when)}</td></tr>`
  ).join("");
  el.innerHTML=`<div class="abody"><table><thead><tr><th>Preset</th><th>Mode</th><th>Write Avg</th><th>Read (25K)</th><th>Time</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}
async function runBenchmark(mode){
  const b1=document.getElementById("benchBtn"), b2=document.getElementById("benchFullBtn"), out=document.getElementById("benchOut");
  b1.disabled=true; b2.disabled=true;
  out.style.display="block";
  out.textContent=`▶ Starting live ${mode} benchmark on ${curModel}...\n`;
  try{
    const r = await apiFetch("/api/benchmark", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({model: curModel, mode, stream: true}),
    });
    const ct = r.headers.get("Content-Type") || "";
    if(ct.includes("text/event-stream")){
      const reader = r.body.getReader(), dec = new TextDecoder();
      let buf = "", donePayload = null;
      while(true){
        const {value, done} = await reader.read();
        if(done) break;
        buf += dec.decode(value, {stream: true});
        const lines = buf.split("\n");
        buf = lines.pop() || "";
        for(const ln of lines){
          if(!ln.startsWith("data: ")) continue;
          const ev = JSON.parse(ln.slice(6));
          if(ev.line !== undefined){
            out.textContent += ev.line + "\n";
            out.scrollTop = out.scrollHeight;
          }
          if(ev.done){
            donePayload = ev;
          }
        }
      }
      if(donePayload && donePayload.ok){
        benchHistory.unshift({
          model: curModel,
          mode,
          write_avg: donePayload.write_avg || "--",
          read_tps: donePayload.read_tps || "--",
          when: new Date().toLocaleTimeString([], {hour:"2-digit", minute:"2-digit"}),
        });
        localStorage.setItem("krater_bench_history_v1", JSON.stringify(benchHistory.slice(0, 20)));
        renderBenchBoard();
        toast(`Benchmark done: ${donePayload.write_avg || "complete"}`);
      } else {
        toast("Benchmark failed — see output");
      }
    } else {
      const d = await r.json();
      out.textContent = d.output || d.error || "Done.";
      if(d.ok){
        benchHistory.unshift({
          model: curModel,
          mode,
          write_avg: d.write_avg || "--",
          read_tps: d.read_tps || "--",
          when: new Date().toLocaleTimeString([], {hour:"2-digit", minute:"2-digit"}),
        });
        localStorage.setItem("krater_bench_history_v1", JSON.stringify(benchHistory.slice(0, 20)));
        renderBenchBoard();
        toast(`Benchmark done: ${d.write_avg || "complete"}`);
      } else {
        toast("Benchmark failed — see output");
      }
    }
  }catch(err){
    out.textContent += "\nError: " + err.message;
  }finally{
    b1.disabled=false; b2.disabled=false;
  }
}

async function revertTurnEdits(idx){
  const c = chats.find(x => x.id === curId);
  if(!c || !c.messages[idx]) return;
  const m = c.messages[idx];
  const ws = m.workspaceAtRun || workspaceDir;
  if(!m.fileBackups?.length){ toast("No file edits to revert"); return; }
  try{
    const r = await apiFetch("/api/revert", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({workspace: ws, backups: m.fileBackups}),
    });
    const d = await r.json();
    if(d.ok){
      m.reverted = true;
      saveChats();renderMsgs();
      toast(`Reverted ${d.restored.length} file(s)!`);
    } else {
      toast(d.error || "Could not revert edits");
    }
  }catch(err){
    toast("Revert failed: " + err.message);
  }
}

async function loadModelPacks(){
  const el = document.getElementById("modelPackList");
  if(!el) return;
  try{
    const r = await apiFetch("/api/model-packs");
    if(!r.ok) return;
    const d = await r.json();
    el.innerHTML = (d.packs || []).map(p => {
      const reclaimBtn = p.reclaim_gb > 0
        ? `<button class="pill-btn" style="margin-right:8px;color:#fcd34d" onclick="reclaimPackDisk('${esc(p.id)}', ${p.reclaim_gb})">Reclaim ${p.reclaim_gb} GB</button>`
        : "";
      const st = p.installed
        ? `${reclaimBtn}<span style="color:var(--ok);font-weight:600;font-size:11.5px">Installed</span>`
        : `<button class="pill-btn" onclick="installModelPack('${esc(p.id)}')">Install (${esc(p.size)})</button>`;
      return `<div class="pack-row"><div><b>${esc(p.name)}</b> <span style="color:var(--dim)">· ${esc(p.size)}</span><div style="color:var(--muted);font-size:11.5px;margin-top:2px">${esc(p.note)}</div></div><div style="display:flex;align-items:center">${st}</div></div>`;
    }).join("");
  }catch(_){}
}
async function reclaimPackDisk(packId, gb){
  const r = await apiFetch("/api/model-cleanup", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({pack: packId}),
  });
  const d = await r.json();
  if(d.ok){
    toast(`Reclaimed ${gb} GB (removed unspliced base download)`);
    loadModelPacks();
  } else {
    toast(d.error || "Cleanup failed");
  }
}

async function installModelPack(packId){
  const out = document.getElementById("packOut");
  if(!out) return;
  out.style.display = "block";
  out.textContent = `Installing ${packId} via krater/models.py...\n`;
  toast(`Starting download for ${packId}...`);
  try{
    const r = await apiFetch("/api/model-install", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({pack: packId}),
    });
    const reader = r.body.getReader(), dec = new TextDecoder();
    let buf = "", doneEv = null;
    while(true){
      const {value, done} = await reader.read();
      if(done) break;
      buf += dec.decode(value, {stream: true});
      const lines = buf.split("\n"); buf = lines.pop() || "";
      for(const ln of lines){
        if(!ln.startsWith("data: ")) continue;
        const ev = JSON.parse(ln.slice(6));
        if(ev.line !== undefined){
          out.textContent += ev.line + "\n";
          out.scrollTop = out.scrollHeight;
        }
        if(ev.done) doneEv = ev;
      }
    }
    if(doneEv?.ok){
      toast(`Installed ${packId}! Click 'Restart Services' to load its presets.`);
      loadModelPacks();
    } else {
      toast(`Install failed for ${packId} — see log`);
    }
  }catch(err){
    out.textContent += "\nError: " + err.message;
  }
}

async function loadTools(){
  try{
    const r=await apiFetch("/api/tools");
    if(r.ok){const d=await r.json();agentTools=d.tools||[];webSearchTool=d.web_search_tool||null;webTools=d.web_tools||[];}
  }catch(_){}
}
document.getElementById("wsInput").value = workspaceDir;
document.getElementById("sysPromptInput").value = customSysPrompt;
syncThinkBtn();
syncJsonBtn();
renderWebAccess();
setTemp(samplingTemp);
renderSecurityPolicy();
renderPipelineUi();
renderStepBtn();
renderSearx();
renderBenchBoard();
setMode(appMode);
renderPresets();loadModels();loadModelPacks();loadTools();renderHist();renderMsgs();initChatsFromDisk();refreshWorkspaceAgentsMd();pollStatus();setInterval(pollStatus,2500);
</script>
</body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _add_security_headers(self):
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'",
        )

    def _check_csrf(self) -> bool:
        origin = self.headers.get("Origin")
        if origin and origin not in ALLOWED_ORIGINS:
            self._send_json({"error": "forbidden origin"}, 403)
            return False
        tok = self.headers.get("X-Krater-Token", "")
        if not secrets.compare_digest(tok, CSRF_TOKEN):
            self._send_json({"error": "invalid token"}, 403)
            return False
        return True

    def _send_json(self, obj, code=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._add_security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_HEAD(self):
        if self.path == "/" or self.path.startswith("/?"):
            self.send_response(200)
            self._add_security_headers()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
        elif self.path == "/icon.svg":
            self.send_response(200)
            self._add_security_headers()
            self.send_header("Content-Type", "image/svg+xml")
            self.end_headers()
        else:
            self.send_error(404)

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/?"):
            raw = HTML_TEMPLATE.replace("__CSRF_TOKEN__", CSRF_TOKEN).encode("utf-8")
            self.send_response(200)
            self._add_security_headers()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        elif self.path == "/icon.svg":
            raw = ICON_SVG.encode("utf-8")
            self.send_response(200)
            self._add_security_headers()
            self.send_header("Content-Type", "image/svg+xml")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        elif self.path == "/healthz":
            self._send_json({"ok": True})
        elif self.path == "/api/status":
            if not self._check_csrf():
                return
            stats = read_gpu_stats()
            stats["krater_active"] = service_active("krater.service")
            stats["opencode_active"] = service_active("krater-opencode.service")
            stats["sandbox_available"] = bool(BWRAP_BIN)
            hb = find_headless_browser()
            stats["headless_browser"] = Path(hb).name if hb else ""
            if stats["krater_active"]:
                stats.update(read_engine_status())
            else:
                stats.update({"engine_loaded": False, "engine_loading": False, "engine_model": ""})
            self._send_json(stats)
        elif self.path == "/api/chats":
            if not self._check_csrf():
                return
            self._send_json({"chats": load_saved_chats()})
        elif self.path.startswith("/api/workspace-instructions"):
            if not self._check_csrf():
                return
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            ws = qs.get("workspace", [""])[0]
            self._send_json(read_workspace_agents_md(ws))
        elif self.path.startswith("/api/workspace-files"):
            if not self._check_csrf():
                return
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            ws = qs.get("workspace", [""])[0]
            self._send_json({"files": list_workspace_files_flat(ws)})
        elif self.path.startswith("/api/workspace-git"):
            if not self._check_csrf():
                return
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            ws = qs.get("workspace", [""])[0]
            self._send_json(read_workspace_git_summary(ws))
        elif self.path.startswith("/api/workspace-read"):
            if not self._check_csrf():
                return
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            ws_str = qs.get("workspace", [""])[0]
            rel = qs.get("path", [""])[0]
            try:
                ws = Path(os.path.expanduser(ws_str.strip())).resolve()
                fp = _resolve_in_workspace(ws, rel)
                if not fp.is_file() or _is_binary_file(fp):
                    self._send_json({"ok": False, "error": "Cannot attach binary or missing file"}, 400)
                    return
                txt = fp.read_text(encoding="utf-8", errors="replace")
                if len(txt) > MAX_DOC_CHARS:
                    txt = txt[:MAX_DOC_CHARS] + f"\n... [truncated at {MAX_DOC_CHARS} chars]"
                self._send_json({"ok": True, "filename": str(fp.relative_to(ws)), "text": txt, "chars": len(txt)})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
        elif self.path == "/api/tools":
            if not self._check_csrf():
                return
            self._send_json({"tools": TOOL_SCHEMAS, "web_search_tool": WEB_SEARCH_SCHEMA, "web_tools": WEB_TOOLS_SCHEMAS})
        elif self.path == "/api/models":
            if not self._check_csrf():
                return
            try:
                with urllib.request.urlopen(f"http://{KRATER_HOST}:{KRATER_PORT}/v1/models", timeout=5) as r:
                    data = json.loads(r.read().decode("utf-8"))
                ids = [m["id"] for m in data.get("data", []) if m.get("id")]
                self._send_json({"models": ids})
            except Exception:
                self._send_json({"models": []})
        elif self.path == "/api/model-packs":
            if not self._check_csrf():
                return
            self._send_json({"packs": get_model_packs_status()})
        else:
            self.send_error(404)

    def do_POST(self):
        if not self._check_csrf():
            return
        parsed = urllib.parse.parse_url(self.path) if hasattr(urllib.parse, "parse_url") else urllib.parse.urlparse(self.path)
        if parsed.path == "/api/chat":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_CHAT_BODY_BYTES:
                self._send_json({"error": "invalid payload size"}, 413)
                return
            body = self.rfile.read(length)
            fwd_headers = {"Content-Type": "application/json"}
            sess = (self.headers.get("X-Krater-Session") or "").strip()[:128]
            req_id = (self.headers.get("X-Krater-Req-Id") or "").strip()[:128]
            if sess:
                fwd_headers["X-Session-Id"] = sess
                fwd_headers["X-Session-Conversations"] = "1"
            if req_id:
                fwd_headers["X-Client-Request-Id"] = req_id
            conn = http.client.HTTPConnection(KRATER_HOST, KRATER_PORT, timeout=600)
            try:
                conn.request("POST", "/v1/chat/completions", body=body, headers=fwd_headers)
                resp = conn.getresponse()
                self.send_response(resp.status)
                self._add_security_headers()
                self.send_header("Content-Type", resp.getheader("Content-Type", "text/event-stream"))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                while True:
                    chunk = resp.read(1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as exc:
                self._send_json({"error": str(exc)}, 502)
            finally:
                conn.close()
        elif parsed.path == "/api/chats":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_CHAT_BODY_BYTES:
                self._send_json({"ok": False, "error": "invalid payload size"}, 413)
                return
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                chats_list = payload.get("chats")
                if not isinstance(chats_list, list):
                    self._send_json({"ok": False, "error": "chats must be a list"}, 400)
                    return
                save_chats_to_disk(chats_list)
                self._send_json({"ok": True})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
        elif parsed.path == "/api/unload":
            try:
                req = urllib.request.Request(
                    f"http://{KRATER_HOST}:{KRATER_PORT}/v1/unload",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=30):
                    pass
                self._send_json({"ok": True})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 502)
        elif parsed.path == "/api/load":
            length = int(self.headers.get("Content-Length", "0"))
            model_payload = b"{}"
            if 0 < length <= 2048:
                try:
                    d = json.loads(self.rfile.read(length).decode("utf-8"))
                    if d.get("model"):
                        model_payload = json.dumps({"model": str(d["model"])}).encode("utf-8")
                except Exception:
                    pass
            try:
                req = urllib.request.Request(
                    f"http://{KRATER_HOST}:{KRATER_PORT}/v1/load",
                    data=model_payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=180):
                    pass
                self._send_json({"ok": True})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 502)
        elif parsed.path == "/api/answer-now":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 2048:
                self._send_json({"ok": False, "error": "invalid payload"}, 400)
                return
            try:
                d = json.loads(self.rfile.read(length).decode("utf-8"))
                rid = str(d.get("request_id", "")).strip()
                req = urllib.request.Request(
                    f"http://{KRATER_HOST}:{KRATER_PORT}/v1/answer_now",
                    data=json.dumps({"request_id": rid}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    resp_data = json.loads(r.read().decode("utf-8"))
                self._send_json({"ok": True, **resp_data})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
        elif parsed.path == "/api/model-cleanup":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 2048:
                self._send_json({"ok": False, "error": "invalid payload"}, 400)
                return
            try:
                d = json.loads(self.rfile.read(length).decode("utf-8"))
                pack_id = str(d.get("pack", "")).strip()
                item = next((p for p in MODEL_PACK_CATALOG if p["id"] == pack_id), None)
                if not item or not item["raw_file"] or not item["spliced_file"]:
                    self._send_json({"ok": False, "error": "no cleanup needed for this pack"}, 400)
                    return
                models_dir = HERE.parent.parent / "models"
                raw_p = models_dir / item["raw_file"]
                spl_p = models_dir / item["spliced_file"]
                if not spl_p.is_file():
                    self._send_json({"ok": False, "error": "spliced model not present yet"}, 400)
                    return
                if raw_p.is_file():
                    raw_p.unlink()
                self._send_json({"ok": True})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 500)
        elif parsed.path == "/api/open-agent":
            launcher = HERE / "launch_agent.sh"
            if not launcher.exists():
                self._send_json({"ok": False}, 404)
                return
            subprocess.Popen(
                ["bash", str(launcher)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._send_json({"ok": True})
        elif parsed.path == "/api/benchmark":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 4096:
                self._send_json({"ok": False, "error": "invalid payload"}, 400)
                return
            try:
                req_data = json.loads(self.rfile.read(length).decode("utf-8"))
                model = str(req_data.get("model", "qwen4-128k")).strip()
                mode = str(req_data.get("mode", "quick")).strip()
                want_stream = bool(req_data.get("stream", False))
                if not model or any(c in model for c in " ;&|$`"):
                    self._send_json({"ok": False, "error": "invalid model name"}, 400)
                    return
                repo_root = HERE.parent.parent
                venv_py = repo_root / ".venv/bin/python"
                py_bin = str(venv_py) if venv_py.exists() else sys.executable
                bench_py = repo_root / "krater/bench.py"
                cmd = [py_bin, "-u", str(bench_py), model, "--url", f"http://{KRATER_HOST}:{KRATER_PORT}"]
                if mode == "quick":
                    cmd += ["--what", "write", "--tokens", "180"]
                env = dict(os.environ, PYTHONUNBUFFERED="1")

                if want_stream:
                    self.send_response(200)
                    self._add_security_headers()
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    proc = subprocess.Popen(
                        cmd,
                        cwd=str(repo_root),
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        bufsize=1,
                        env=env,
                        start_new_session=True,
                    )
                    collected = []
                    try:
                        assert proc.stdout is not None
                        for raw_ln in proc.stdout:
                            ln = raw_ln.rstrip("\r\n")
                            collected.append(ln)
                            pkt = f"data: {json.dumps({'line': ln})}\n\n".encode("utf-8")
                            self.wfile.write(pkt)
                            self.wfile.flush()
                        proc.wait(timeout=10)
                    except (BrokenPipeError, ConnectionResetError):
                        try:
                            os.killpg(proc.pid, 15)
                        except OSError:
                            pass
                        return
                    out = "\n".join(collected).strip()
                    wm = re.search(r"write\s+AVERAGE\s+\d+\s+tokens\s+([\d.]+)\s+tok/s", out)
                    rm = re.search(r"read\s+\d+\s+tokens\s+([\d.]+)\s+tok/s", out)
                    done_evt = {
                        "done": True,
                        "ok": proc.returncode == 0,
                        "output": out,
                        "write_avg": f"{wm.group(1)} tok/s" if wm else "--",
                        "read_tps": f"{rm.group(1)} tok/s" if rm else ("--" if mode == "quick" else "n/a"),
                    }
                    self.wfile.write(f"data: {json.dumps(done_evt)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                else:
                    proc = subprocess.run(cmd, cwd=str(repo_root), capture_output=True, text=True, timeout=300, env=env)
                    out = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
                    wm = re.search(r"write\s+AVERAGE\s+\d+\s+tokens\s+([\d.]+)\s+tok/s", out)
                    rm = re.search(r"read\s+\d+\s+tokens\s+([\d.]+)\s+tok/s", out)
                    self._send_json({
                        "ok": proc.returncode == 0,
                        "output": out,
                        "write_avg": f"{wm.group(1)} tok/s" if wm else "--",
                        "read_tps": f"{rm.group(1)} tok/s" if rm else ("--" if mode == "quick" else "n/a"),
                    })
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 500)
        elif parsed.path == "/api/tool":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 8 * 1024 * 1024:
                self._send_json({"ok": False, "output": "invalid tool payload"}, 413)
                return
            try:
                req_data = json.loads(self.rfile.read(length).decode("utf-8"))
                ws = str(req_data.get("workspace", ""))
                name = str(req_data.get("name", ""))
                args = req_data.get("arguments") or {}
                searx = str(req_data.get("searx_url", "") or "")
                use_sandbox = req_data.get("sandbox", True) is not False
                web_access = bool(req_data.get("web_access", False))
                if not isinstance(args, dict):
                    args = {}
                result = execute_tool(ws, name, args, searx_url=searx, sandbox=use_sandbox, web_access=web_access)
                self._send_json(result)
            except Exception as exc:
                self._send_json({"ok": False, "summary": "tool error", "output": str(exc)}, 400)
        elif parsed.path == "/api/fetch-url":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 32768:
                self._send_json({"ok": False, "error": "invalid URL payload"}, 400)
                return
            try:
                req_data = json.loads(self.rfile.read(length).decode("utf-8"))
                if not req_data.get("web_access"):
                    self._send_json({"ok": False, "error": "Web Access is Off (Air-Gapped). Enable 'Web: On' first."}, 403)
                    return
                raw_url = str(req_data.get("url", "")).strip()
                visual = bool(req_data.get("visual", False))
                res = fetch_reference_url(raw_url, render_js=visual, capture_screenshot=visual)
                if not res.get("ok"):
                    self._send_json({"ok": False, "error": res.get("error") or res.get("output") or "URL fetch failed"}, 400)
                    return
                u_parsed = urllib.parse.urlparse(res.get("url") or raw_url)
                label = ((u_parsed.netloc or "web") + (u_parsed.path or "")).rstrip("/")[:44] or "webpage"
                self._send_json({
                    "ok": True,
                    "url": res.get("url"),
                    "title": res.get("title"),
                    "filename": f"web:{label}",
                    "text": res.get("text") or res.get("output") or "",
                    "chars": res.get("chars") or len(res.get("output") or ""),
                    "image_data_url": res.get("image_data_url") or "",
                })
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
        elif parsed.path == "/api/revert":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 16 * 1024 * 1024:
                self._send_json({"ok": False, "error": "invalid revert payload"}, 413)
                return
            try:
                req_data = json.loads(self.rfile.read(length).decode("utf-8"))
                ws = str(req_data.get("workspace", ""))
                backups = req_data.get("backups") or []
                self._send_json(revert_backups(ws, backups))
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
        elif parsed.path == "/api/extract-doc":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 24 * 1024 * 1024:
                self._send_json({"ok": False, "error": "document exceeds 24 MiB cap"}, 413)
                return
            try:
                req_data = json.loads(self.rfile.read(length).decode("utf-8"))
                fname = str(req_data.get("filename", "document.txt"))
                b64 = str(req_data.get("data_b64", ""))
                if "," in b64:
                    b64 = b64.split(",", 1)[1]
                raw = base64.b64decode(b64)
                self._send_json(extract_document_text(fname, raw))
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
        elif parsed.path == "/api/model-install":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 2048:
                self._send_json({"ok": False, "error": "invalid payload"}, 400)
                return
            try:
                req_data = json.loads(self.rfile.read(length).decode("utf-8"))
                pack = str(req_data.get("pack", "")).strip()
                valid_packs = {p["id"] for p in MODEL_PACK_CATALOG}
                if pack not in valid_packs:
                    self._send_json({"ok": False, "error": f"unknown model pack: {pack}"}, 400)
                    return
                repo_root = HERE.parent.parent
                venv_py = repo_root / ".venv/bin/python"
                py_bin = str(venv_py) if venv_py.exists() else sys.executable
                cmd = [py_bin, "-u", str(repo_root / "krater/models.py"), pack]
                env = dict(os.environ, PYTHONUNBUFFERED="1")
                self.send_response(200)
                self._add_security_headers()
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(repo_root),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    env=env,
                    start_new_session=True,
                )
                try:
                    assert proc.stdout is not None
                    for raw_ln in proc.stdout:
                        ln = raw_ln.rstrip("\r\n")
                        self.wfile.write(f"data: {json.dumps({'line': ln})}\n\n".encode("utf-8"))
                        self.wfile.flush()
                    proc.wait(timeout=30)
                except (BrokenPipeError, ConnectionResetError):
                    try:
                        os.killpg(proc.pid, 15)
                    except OSError:
                        pass
                    return
                self.wfile.write(f"data: {json.dumps({'done': True, 'ok': proc.returncode == 0, 'packs': get_model_packs_status()})}\n\n".encode("utf-8"))
                self.wfile.flush()
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 500)
        elif parsed.path == "/api/workspace-learn":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 32768:
                self._send_json({"ok": False, "error": "invalid payload"}, 400)
                return
            try:
                req_data = json.loads(self.rfile.read(length).decode("utf-8"))
                ws_str = str(req_data.get("workspace", "")).strip()
                note = str(req_data.get("note", "")).strip()
                if not ws_str or not note:
                    self._send_json({"ok": False, "error": "workspace and note are required"}, 400)
                    return
                ws = Path(os.path.expanduser(ws_str)).resolve()
                if not ws.is_dir():
                    self._send_json({"ok": False, "error": "workspace directory does not exist"}, 400)
                    return
                target = _resolve_in_workspace(ws, "AGENTS.md")
                existing = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else "# Workspace Agent Rules\n"
                if not existing.endswith("\n"):
                    existing += "\n"
                target.write_text(existing + f"- {note}\n", encoding="utf-8")
                self._send_json({"ok": True, "path": str(target)})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
        elif parsed.path == "/api/feedback":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 65536:
                self._send_json({"error": "invalid payload"}, 400)
                return
            try:
                entry = json.loads(self.rfile.read(length).decode("utf-8"))
                KRATER_CFG_DIR.mkdir(parents=True, exist_ok=True)
                fb_file = KRATER_CFG_DIR / "feedback.jsonl"
                with open(fb_file, "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
                self._send_json({"ok": True})
            except Exception as exc:
                self._send_json({"ok": False, "error": str(exc)}, 400)
        elif parsed.path == "/api/opencode-token":
            self._send_json({"password": read_opencode_password()})
        elif parsed.path == "/api/service":
            qs = urllib.parse.parse_qs(parsed.query)
            act = qs.get("action", [""])[0]
            if act not in ("restart", "stop"):
                self._send_json({"error": "invalid action"}, 400)
                return
            units = ["krater.service"]
            if (Path.home() / ".config/systemd/user/krater-opencode.service").exists():
                units.append("krater-opencode.service")
            subprocess.Popen(
                ["systemctl", "--user", act, *units],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._send_json({"ok": True})
        else:
            self.send_error(404)


if __name__ == "__main__":
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.serve_forever()
