#!/usr/bin/env python3
"""Krater Studio (Obsidian Cockpit) — Optional standalone local desktop chatbox,
OpenCode Coding Agent hub, and live AMD GPU hardware status bar for Krater on Linux.
Serves strictly on 127.0.0.1:8090 with per-boot CSRF token protection and zero external dependencies.
"""
import glob
import http.client
import json
import os
import secrets
import subprocess
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from agent_tools import TOOL_SCHEMAS, WEB_SEARCH_SCHEMA, execute_tool
HOST = "127.0.0.1"
PORT = int(os.environ.get("KRATER_STUDIO_PORT", "8090"))
KRATER_HOST = "127.0.0.1"
KRATER_PORT = int(os.environ.get("KRATER_PORT", "8085"))
OPENCODE_ENV = Path.home() / ".config/krater/opencode.env"
CSRF_TOKEN = secrets.token_urlsafe(24)
MAX_CHAT_BODY_BYTES = 32 * 1024 * 1024  # 32 MiB cap for multimodal base64 image requests
ALLOWED_ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}


def read_gpu_stats():
    vram_used = vram_total = 0
    temp_c = None
    profile = "unknown"
    for used_p in sorted(glob.glob("/sys/class/drm/card*/device/mem_info_vram_used")):
        dev = Path(used_p).parent
        try:
            total = int((dev / "mem_info_vram_total").read_text().strip())
            if total > 16 * 1024**3:
                vram_used = int(Path(used_p).read_text().strip())
                vram_total = total
                for tp in sorted(glob.glob(str(dev / "hwmon/hwmon*/temp1_input"))):
                    temp_c = round(int(Path(tp).read_text().strip()) / 1000.0, 1)
                    break
                prof_file = dev / "pp_power_profile_mode"
                if prof_file.exists():
                    for line in prof_file.read_text().splitlines():
                        if "*" in line:
                            profile = line.split(":")[0].strip().split()[-1].rstrip("*")
                            break
                break
        except OSError:
            continue
    gov = "unknown"
    try:
        gov = Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor").read_text().strip()
    except OSError:
        pass
    return {
        "vram_used_gib": round(vram_used / (1024**3), 2),
        "vram_total_gib": round(vram_total / (1024**3), 2),
        "temp_c": temp_c,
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
  --bg: #0b0d13; --rail: #090b10; --side: #0e1118; --bar: #0f121a; --foot: #0c0f16;
  --panel: #131722; --card: #111520; --border: #1c2230; --border2: #283147;
  --text: #e5e7eb; --muted: #94a3b8; --dim: #64748b;
  --accent: #6366f1; --accent2: #818cf8; --accent-soft: rgba(99,102,241,.2);
  --ok: #34d399; --err: #f87171;
  --user-bg: #1b2234; --user-bd: #2b3550; --code-bg: #090c12;
}
*{box-sizing:border-box;margin:0;padding:0;font-family:-apple-system,BlinkMacSystemFont,'Inter','Segoe UI',sans-serif}
body{background:var(--bg);color:var(--text);height:100vh;display:flex;flex-direction:column;overflow:hidden;user-select:none;-webkit-user-select:none}
.wrap{flex:1;display:flex;min-height:0}

/* Slim Left Icon Rail */
.rail{width:56px;background:var(--rail);border-right:1px solid var(--border);display:flex;flex-direction:column;align-items:center;padding:12px 0;gap:10px;flex-shrink:0}
.rlogo{width:36px;height:36px;margin-bottom:4px;cursor:pointer}
.ri{width:38px;height:38px;border-radius:10px;display:flex;align-items:center;justify-content:center;color:var(--dim);background:#111520;border:1px solid transparent;cursor:pointer;font-size:16px;transition:all .15s}
.ri:hover{color:var(--text);border-color:var(--border2)}
.ri.on{background:var(--accent-soft);color:#a5b4fc;border-color:var(--accent)}
.rail-bot{margin-top:auto;display:flex;flex-direction:column;gap:8px;align-items:center}

/* Session Sidebar */
.side{width:238px;background:var(--side);border-right:1px solid var(--border);padding:12px;display:flex;flex-direction:column;gap:10px;flex-shrink:0}
.side.collapsed{display:none}
.newb{background:linear-gradient(135deg,#6366f1,#4f46e5);color:#fff;border:none;padding:9px 10px;border-radius:8px;font-size:12.5px;font-weight:600;cursor:pointer}
.newb:hover{filter:brightness(1.1)}
.sec{font-size:10.5px;color:var(--dim);font-weight:700;letter-spacing:.7px;text-transform:uppercase;margin-top:4px}
.hist{flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:3px}
.si{padding:8px 10px;border-radius:8px;font-size:12.5px;color:var(--muted);cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:6px;border-left:3px solid transparent}
.si:hover{background:#141926;color:var(--text)}
.si.on{background:#171d2b;color:#fff;border-left-color:var(--accent)}
.sdel{opacity:.45;border:none;background:none;color:var(--muted);cursor:pointer;font-size:14px;line-height:1}
.sdel:hover{opacity:1;color:var(--err)}
.preset-box{border-top:1px solid var(--border);padding-top:10px;display:flex;flex-direction:column;gap:6px}
.plist{display:flex;flex-direction:column;gap:4px}
.pitem{background:#131722;border:1px solid #232a3b;color:#94a3b8;padding:7px 9px;border-radius:7px;font-size:12px;text-align:left;cursor:pointer;display:flex;justify-content:space-between;align-items:center}
.pitem:hover{border-color:#4f46e5;color:#e5e7eb}
.pitem.on{background:rgba(99,102,241,.18);border-color:#6366f1;color:#ffffff;font-weight:600}
.ptag{font-size:10.5px;color:#34d399;font-weight:600}

/* Main Area */
.main{flex:1;display:flex;flex-direction:column;min-width:0}
.subbar{height:42px;background:var(--bar);border-bottom:1px solid var(--border);padding:0 16px;display:flex;align-items:center;justify-content:space-between;gap:12px;font-size:12.5px;flex-shrink:0;white-space:nowrap;overflow:hidden}
.sub-left{display:flex;align-items:center;gap:8px;min-width:0;overflow:hidden}
.sub-right{display:flex;align-items:center;gap:8px;flex-shrink:0}
.pill-btn{background:#161b29;border:1px solid var(--border2);color:#cbd5e1;padding:4px 10px;border-radius:7px;font-size:11.5px;font-weight:600;cursor:pointer;white-space:nowrap}
.pill-btn:hover{border-color:var(--accent);color:#fff}
.pill-btn.on{background:var(--accent-soft);border-color:var(--accent);color:#c7d2fe}
.seg{display:inline-flex;background:#131722;border:1px solid var(--border2);border-radius:8px;padding:2px;gap:2px}
.seg button{background:transparent;border:none;color:var(--muted);padding:3px 11px;border-radius:6px;font-size:11.5px;font-weight:600;cursor:pointer}
.seg button.on{background:var(--accent);color:#fff}
.wsbar{background:#0c0f17;border-bottom:1px solid var(--border);padding:6px 16px;display:flex;align-items:center;gap:8px;font-size:12px;flex-shrink:0}
.wsbar.hidden{display:none}
.ws-in{flex:1;background:#131722;border:1px solid var(--border2);color:#e5e7eb;padding:5px 10px;border-radius:7px;font-family:'JetBrains Mono',monospace;font-size:12px;outline:none;user-select:text;-webkit-user-select:text}
.ws-in:focus{border-color:var(--accent)}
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
details.tpill pre{margin:4px 0 6px 6px;padding:8px 10px;background:#090c12;border:1px solid #1e2536;border-radius:7px;white-space:pre-wrap;font-family:'JetBrains Mono',monospace;font-size:11.5px;line-height:1.5;max-height:240px;overflow-y:auto;color:#94a3b8;user-select:text;-webkit-user-select:text}
.scroll-btn{position:absolute;right:24px;bottom:108px;width:34px;height:34px;border-radius:50%;background:#181e2c;border:1px solid #2e3852;color:#e2e8f0;font-size:15px;cursor:pointer;display:none;align-items:center;justify-content:center;box-shadow:0 6px 18px rgba(0,0,0,.45);z-index:20}
.scroll-btn:hover{border-color:var(--accent);color:#fff}
.scroll-btn.show{display:flex}

.pane{flex:1;display:flex;flex-direction:column;min-height:0}
.pane.hidden{display:none}

/* Chat Stream — selectable text ONLY inside chatbox */
.messages{flex:1;overflow-y:auto;padding:24px min(7%,64px);display:flex;flex-direction:column;gap:18px;user-select:text;-webkit-user-select:text;outline:none}
.empty{margin:auto;text-align:center;max-width:480px;display:flex;flex-direction:column;align-items:center;gap:12px;color:var(--muted);user-select:none;-webkit-user-select:none}
.empty h2{color:#fff;font-size:20px;font-weight:700}
.empty p{font-size:13.5px;line-height:1.6}
.mu{align-self:flex-end;background:var(--user-bg);border:1px solid var(--user-bd);padding:11px 15px;border-radius:14px 14px 4px 14px;max-width:76%;font-size:14px;line-height:1.55;white-space:pre-wrap;word-break:break-word}
.mu img{max-width:260px;border-radius:8px;margin-top:8px;display:block;cursor:zoom-in;border:1px solid var(--border2);transition:border-color .15s}
.mu img:hover{border-color:var(--accent)}
.lightbox{position:fixed;inset:0;background:rgba(7,9,14,.88);backdrop-filter:blur(6px);display:none;flex-direction:column;align-items:center;justify-content:center;gap:14px;z-index:200;padding:24px}
.lightbox.open{display:flex}
.lightbox img{max-width:92vw;max-height:78vh;border-radius:10px;border:1px solid var(--border2);box-shadow:0 20px 60px rgba(0,0,0,.65)}
.lb-bar{display:flex;gap:10px;align-items:center}
.ma{background:var(--card);border:1px solid #1f2638;border-radius:14px;padding:16px 20px;display:flex;flex-direction:column;gap:10px;max-width:94%;width:100%}
.ameta{display:flex;justify-content:space-between;align-items:center;gap:10px;font-size:11.5px;color:var(--muted);user-select:none;-webkit-user-select:none}
.ameta-r{display:flex;align-items:center;gap:8px}
.speed{color:var(--ok);font-weight:600}
.copy-msg{opacity:0;transition:opacity .15s}
.ma:hover .copy-msg{opacity:1}
.mactions{display:flex;align-items:center;gap:6px;margin-top:4px;padding-top:8px;border-top:1px solid #1a2030;user-select:none;-webkit-user-select:none}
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
.comp-wrap{padding:10px min(7%,64px) 16px;flex-shrink:0}
.cbox{background:var(--panel);border:1px solid var(--border2);border-radius:12px;padding:10px 13px;display:flex;flex-direction:column;gap:8px}
.cbox:focus-within{border-color:var(--accent)}
textarea{width:100%;background:transparent;border:none;color:var(--text);font-size:14px;resize:none;outline:none;min-height:40px;max-height:180px;line-height:1.5;user-select:text;-webkit-user-select:text}
.cbar{display:flex;justify-content:space-between;align-items:center;gap:8px}
.img-prev{display:flex;gap:8px;flex-wrap:wrap}
.img-prev img{height:52px;border-radius:6px;border:1px solid var(--border2);cursor:pointer}
.send{background:var(--accent);color:#fff;border:none;padding:7px 16px;border-radius:8px;font-size:12.5px;font-weight:600;cursor:pointer}
.send:hover{background:var(--accent2)}
.send:disabled{opacity:.5;cursor:default}

/* Agent & Hardware Cards */
.center-card{margin:auto;width:min(560px,92%);background:var(--card);border:1px solid var(--border2);border-radius:14px;padding:26px;display:flex;flex-direction:column;gap:14px}
.center-card h2{font-size:18px;font-weight:700}
.center-card p{font-size:13.5px;color:var(--muted);line-height:1.6}
.stat-row{display:flex;justify-content:space-between;font-size:13px;padding:8px 0;border-bottom:1px solid var(--border)}
.vbar{height:8px;background:#1a2030;border-radius:5px;overflow:hidden}
.vfill{height:100%;width:0%;background:linear-gradient(90deg,#6366f1,#34d399);transition:width .3s}

/* Bottom Hardware Status Bar */
.foot{height:32px;background:var(--foot);border-top:1px solid var(--border);padding:0 12px;display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:11.5px;color:var(--muted);flex-shrink:0;white-space:nowrap;overflow:hidden}
.fgrp{display:flex;gap:12px;align-items:center;white-space:nowrap}
.dot{width:8px;height:8px;border-radius:50%;background:var(--ok);box-shadow:0 0 7px var(--ok);display:inline-block;margin-right:5px}
.dot.off{background:var(--err);box-shadow:none}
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
    <button class="ri on" id="navChat" title="Chatbox" onclick="switchView('chat')">💬</button>
    <button class="ri" id="navAgent" title="Coding Agent (OpenCode)" onclick="switchView('agent')">⚡</button>
    <button class="ri" id="navHw" title="Hardware & Services" onclick="switchView('hw')">📊</button>
    <div class="rail-bot">
      <button class="ri" title="Toggle Sidebar" onclick="toggleSide()">◧</button>
    </div>
  </div>

  <div class="side" id="side">
    <button class="newb" onclick="newChat()">+ New Session</button>
    <div class="sec">Conversations</div>
    <div class="hist" id="hist"></div>
    <div class="preset-box">
      <div class="sec" style="margin-top:0">Model Preset</div>
      <div class="plist" id="presetList"></div>
    </div>
  </div>

  <div class="main">
    <div class="subbar">
      <div class="sub-left">
        <b id="subTitle" style="color:var(--text)">Chatbox</b>
        <span style="color:var(--dim)">·</span>
        <span id="subModel" style="color:#a5b4fc;font-weight:600">qwen4-128k</span>
      </div>
      <div class="sub-right">
        <div class="seg" title="Switch between Chat and Native Local Coding Agent">
          <button id="modeChat" class="on" onclick="setMode('chat')">Chat</button>
          <button id="modeAgent" onclick="setMode('agent')">⚡ Agent</button>
        </div>
        <button class="pill-btn on" id="thinkBtn" onclick="toggleThink()" title="Thinking: On — Step-by-step reasoning before answering (best for debugging, planning & complex code; ~280–310 tok/s)&#10;Thinking: Off — Direct instant replies with no reasoning delay (best for quick Q&amp;A, edits, JSON &amp; vision; ~420–740 tok/s)">Thinking: On</button>
        <button class="pill-btn" onclick="openAgentWindow()" title="Optional external OpenCode window">OpenCode ↗</button>
      </div>
    </div>
    <div class="wsbar hidden" id="wsBar">
      <span style="color:#a5b4fc;font-weight:600;white-space:nowrap">📁 Workspace:</span>
      <input class="ws-in" id="wsInput" placeholder="/path/to/your/project (e.g. ~/projects/my-app)" oninput="saveWorkspace(this.value)">
      <button class="pill-btn" onclick="pickWorkspace()">Browse...</button>
      <button class="pill-btn" id="stepBtn" onclick="cycleMaxSteps()" title="Click to toggle max autonomous agent steps (250 / ∞ / 80)">Steps: 250</button>
    </div>

    <!-- Chatbox View -->
    <div class="pane" id="paneChat" style="position:relative">
      <div class="messages" id="messages" tabindex="0"></div>
      <button class="scroll-btn" id="scrollBtn" title="Scroll to bottom" onclick="scrollToBottom()">↓</button>
      <div class="comp-wrap">
        <div class="cbox">
          <div class="img-prev" id="imgPrev"></div>
          <textarea id="prompt" placeholder="Message local LLM... (Enter to send, Shift+Enter for newline, Ctrl+V to paste image)"></textarea>
          <div class="cbar">
            <div style="display:flex;gap:8px;align-items:center">
              <label class="pill-btn" style="cursor:pointer">📎 Attach Image<input type="file" id="imgFile" accept="image/*" hidden onchange="attachImage(event)"></label>
            </div>
            <div style="display:flex;gap:8px">
              <button class="pill-btn" id="stopBtn" onclick="stopGen()" style="display:none">Stop</button>
              <button class="send" id="sendBtn" onclick="sendMsg()">Send ↵</button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- Coding Agent View -->
    <div class="pane hidden" id="paneAgent">
      <div class="center-card">
        <h2>OpenCode Local Coding Agent</h2>
        <p>Launch your autonomous local coding agent (multi-file edits, inline diffs, shell commands, Plan &amp; Build modes) powered locally by your Krater server.</p>
        <div class="stat-row"><span>Agent Server (127.0.0.1:4096)</span><b id="agentSt" style="color:var(--ok)">● Online</b></div>
        <div class="stat-row"><span>Login Username (first time only)</span><b>opencode</b></div>
        <div style="display:flex;gap:10px;margin-top:6px">
          <button class="send" style="padding:10px 18px" onclick="openAgentWindow()">Launch OpenCode App Window ↗</button>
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
          <div class="stat-row"><span>GPU Temp / Power Profile</span><b id="hwGpu">--</b></div>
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
            <h2>In-App Benchmark &amp; Leaderboard</h2>
            <div style="display:flex;gap:8px;align-items:center">
              <button class="send" id="benchBtn" style="padding:7px 14px" onclick="runBenchmark('quick')">▶ Quick Bench</button>
              <button class="pill-btn" id="benchFullBtn" style="padding:7px 12px" onclick="runBenchmark('full')">Full 25K Bench</button>
            </div>
          </div>
          <p style="font-size:12.5px">Benchmarks your active preset (<b id="benchModel">qwen4-128k</b>) live and records results locally so you can compare presets and tuning.</p>
          <pre id="benchOut" style="display:none;background:#090c12;border:1px solid var(--border2);border-radius:8px;padding:10px 12px;font-family:'JetBrains Mono',monospace;font-size:11.5px;line-height:1.5;max-height:180px;overflow-y:auto;color:#cbd5e1;white-space:pre-wrap;user-select:text;-webkit-user-select:text"></pre>
          <div id="benchBoard"></div>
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
    <span style="color:var(--ok);font-weight:600" id="fProf">--</span>
  </div>
  <div class="fgrp">
    <span id="fSpeed">Ready</span>
    <span style="color:#a5b4fc;font-weight:600" id="fCpu">--</span>
    <button class="fbtn" onclick="freeVram()">Free VRAM</button>
  </div>
</div>
<div class="lightbox" id="lightbox" onclick="if(event.target===this)closeLightbox()">
  <img id="lbImg" alt="Preview">
  <div class="lb-bar">
    <button class="pill-btn" onclick="lbCopyImage()">📋 Copy Image</button>
    <button class="pill-btn" onclick="lbSaveImage()">💾 Save PNG</button>
    <button class="pill-btn" onclick="closeLightbox()">✕ Close (Esc)</button>
  </div>
</div>
<div class="toast" id="toast"></div>

<script>
let CSRF = "__CSRF_TOKEN__";
const storeKey = "krater_studio_chats_v1";
let chats = JSON.parse(localStorage.getItem(storeKey) || "[]");
// Clean up any interrupted streaming state left over from a previous window close
chats.forEach(c => (c.messages || []).forEach(m => {
  if (m.live) {
    m.live = false;
    m.status = "";
    if (!m.text && !m.thinking) m.meta = "Interrupted — click Retry";
  }
}));
let curId = chats[0]?.id || null;
let curModel = localStorage.getItem("krater_model") || "qwen4-128k";
let appMode = localStorage.getItem("krater_mode") || "chat";
let workspaceDir = localStorage.getItem("krater_workspace") || "";
let maxAgentSteps = parseInt(localStorage.getItem("krater_max_steps") ?? "250", 10);
if (Number.isNaN(maxAgentSteps)) maxAgentSteps = 250;
let searxEnabled = localStorage.getItem("krater_searx_on") === "1";
let searxUrl = localStorage.getItem("krater_searx_url") || "http://127.0.0.1:8888";
let benchHistory = JSON.parse(localStorage.getItem("krater_bench_history_v1") || "[]");
let agentTools = [];
let webSearchTool = null;
let presets = ["qwen4-128k", "qwen4-256k", "qwen4-128k-busy"];
let pendingImgs = [];
let abortCtrl = null;
let thinkingOn = true;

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
document.addEventListener("keydown", e => { if(e.key === "Escape") closeLightbox(); });
function toast(m){const t=document.getElementById("toast");t.textContent=m;t.classList.add("show");setTimeout(()=>t.classList.remove("show"),2400)}
function toggleSide(){document.getElementById("side").classList.toggle("collapsed")}
function presetTag(m){
  if(m.includes("256k")) return ['256K','#a5b4fc'];
  if(m.includes("busy")) return ['Low VRAM','#94a3b8'];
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
    const s2=document.createElement("span");s2.className="ptag";s2.style.color=col;s2.textContent=tag;
    b.appendChild(s1);b.appendChild(s2);el.appendChild(b);
  });
  document.getElementById("subModel").textContent=curModel;
}
function selectModel(m){
  curModel=m;localStorage.setItem("krater_model",m);renderPresets();
  const bm=document.getElementById("benchModel");if(bm) bm.textContent=m;
}
function toggleThink(){
  thinkingOn=!thinkingOn;
  const b=document.getElementById("thinkBtn");
  b.textContent=thinkingOn?"Thinking: On":"Thinking: Off";
  b.classList.toggle("on",thinkingOn);
}
function setMode(m){
  appMode = m;
  localStorage.setItem("krater_mode", m);
  document.getElementById("modeChat").classList.toggle("on", m==="chat");
  document.getElementById("modeAgent").classList.toggle("on", m==="agent");
  document.getElementById("wsBar").classList.toggle("hidden", m!=="agent");
  document.getElementById("subTitle").textContent = m==="agent" ? "Local Coding Agent" : "Chatbox";
  promptEl.placeholder = m==="agent"
    ? "Give the local agent a coding task in your workspace... (reads/edits files & runs build/tests)"
    : "Message local LLM... (Enter to send, Shift+Enter for newline, Ctrl+V to paste image)";
}
function saveWorkspace(v){workspaceDir = v.trim(); localStorage.setItem("krater_workspace", workspaceDir);}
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
  ["chat","agent","hw"].forEach(k=>{
    document.getElementById("pane"+k[0].toUpperCase()+k.slice(1)).classList.toggle("hidden",k!==v);
    document.getElementById("nav"+k[0].toUpperCase()+k.slice(1)).classList.toggle("on",k===v);
  });
  document.getElementById("subTitle").textContent=v==="chat"?"Chatbox":v==="agent"?"Coding Agent":"Hardware & Services";
}

// Scope Ctrl+A strictly to the chatbox messages (or prompt textarea when typing)
document.addEventListener("keydown", e => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a") {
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

function saveChats(){
  const clean = chats.slice(0,40).map(c => ({
    ...c,
    messages: c.messages.map(m => ({...m, live: false, status: ""}))
  }));
  localStorage.setItem(storeKey, JSON.stringify(clean));
}
function getCur(){let c=chats.find(x=>x.id===curId);if(!c){c={id:String(Date.now()),title:"New Session",messages:[]};chats.unshift(c);curId=c.id;saveChats()}return c}
function newChat(){switchView("chat");const c={id:String(Date.now()),title:"New Session",messages:[]};chats.unshift(c);curId=c.id;saveChats();renderHist();renderMsgs();document.getElementById("prompt").focus()}
function delChat(id,e){e.stopPropagation();chats=chats.filter(x=>x.id!==id);if(curId===id)curId=chats[0]?.id||null;saveChats();renderHist();renderMsgs()}

function esc(s){return s.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;")}
function inlineMd(s){
  return esc(s)
    .replace(/`([^`]+)`/g,"<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g,"<b>$1</b>")
    .replace(/\*([^*\n]+)\*/g,"<i>$1</i>");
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
      while(i<lines.length && /^\s*[-*]\s+/.test(lines[i])){items.push(inlineMd(lines[i].replace(/^\s*[-*]\s+/,"")));i++}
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
  const parts=txt.split(/```(\w*)\n?([\s\S]*?)```/g);
  let out="";
  for(let i=0;i<parts.length;i++){
    if(i%3===0){
      if(parts[i]) out+=renderBlocks(parts[i]);
    } else if(i%3===1){
      const lang=parts[i]||"code", code=parts[i+1]||"";
      const cid="c"+Math.random().toString(36).slice(2,9);
      out+=`<div class="codeblock"><div class="codehdr"><span>${esc(lang)}</span><button class="fbtn" onclick="copyCode('${cid}')">Copy</button></div><pre><code id="${cid}">${esc(code)}</code></pre></div>`;
      i++;
    }
  }
  return out;
}
function copyCode(id){navigator.clipboard.writeText(document.getElementById(id).textContent);toast("Code copied!")}
function copyReply(idx){
  const c=chats.find(x=>x.id===curId);
  if(c&&c.messages[idx]){navigator.clipboard.writeText(c.messages[idx].text||"");toast("Reply copied!")}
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

function renderHist(){
  const el=document.getElementById("hist");el.innerHTML="";
  chats.forEach(c=>{
    const d=document.createElement("div");d.className="si"+(c.id===curId?" on":"");
    d.onclick=()=>{curId=c.id;switchView("chat");renderHist();renderMsgs()};
    const sp=document.createElement("span");
    sp.style.cssText="overflow:hidden;text-overflow:ellipsis;white-space:nowrap";
    sp.textContent=c.title;
    const bt=document.createElement("button");bt.className="sdel";bt.textContent="×";
    bt.onclick=(ev)=>delChat(c.id,ev);
    d.appendChild(sp);d.appendChild(bt);el.appendChild(d);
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

function buildAiCard(m, idx){
  const d=document.createElement("div");d.className="ma";
  d.innerHTML=`<div class="ameta"><span><b style="color:#a5b4fc">${esc(m.model||curModel)}</b> · Local</span><span class="ameta-r"><span class="speed"></span></span></div><div class="status-slot"></div><details class="think" style="display:none"><summary></summary><pre></pre></details><div class="tools-slot"></div><div class="abody"></div><div class="mactions" style="display:none"><button class="act-btn" onclick="copyReply(${idx})" title="Copy response">📋 Copy</button><button class="act-btn" onclick="retryReply(${idx})" title="Regenerate this response">↻ Retry</button><button class="act-btn" onclick="forkChat(${idx})" title="Fork conversation from here">⑂ Fork</button><button class="act-btn btn-good" onclick="rateReply(${idx},'good')" title="Good response">👍</button><button class="act-btn btn-bad" onclick="rateReply(${idx},'bad')" title="Bad response">👎</button></div>`;
  patchAiCard(d, m);
  return d;
}
function toolIcon(name){
  if(name==="list_files") return "📂";
  if(name==="search_files") return "🔎";
  if(name==="read_file") return "📖";
  if(name==="write_file" || name==="edit_file") return "✏️";
  if(name==="run_command") return "⚡";
  return "🔧";
}
function patchAiCard(d, m){
  d.querySelector(".speed").textContent=m.meta||"";
  const st=d.querySelector(".status-slot");
  if(m.live && m.status){
    st.innerHTML=`<div class="status-pill"><span class="pdot"></span>${esc(m.status)}</div>`;
  } else {
    st.innerHTML="";
  }
  const det=d.querySelector("details.think");
  if(m.thinking){
    det.style.display="block";
    det.querySelector("summary").textContent=(m.live && !m.text)?`Thinking... (${m.thinkSec||"0.0"}s)`:`Thought${m.thinkSec?` for ${m.thinkSec}s`:""}`;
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
        `<details class="tpill ${t.ok===false?'err':'ok'}"><summary><span>${toolIcon(t.name)} ${esc(t.summary)}</span><span style="font-size:10.5px;color:${t.ok===false?'#fca5a5':'#34d399'}">${t.running?'running...':(t.ok===false?'error':'done')}</span></summary><pre>${esc(t.output||"")}</pre></details>`
      ).join("");
    } else {
      const lastEl = tlist.lastElementChild;
      if(lastEl){
        lastEl.className = "tpill " + (last.ok===false ? "err" : "ok");
        lastEl.querySelector("summary").innerHTML = `<span>${toolIcon(last.name)} ${esc(last.summary)}</span><span style="font-size:10.5px;color:${last.ok===false?'#fca5a5':'#34d399'}">${last.running?'running...':(last.ok===false?'error':'done')}</span>`;
        lastEl.querySelector("pre").textContent = last.output || "";
      }
    }
  } else {
    tslot.innerHTML = "";
  }
  const body=d.querySelector(".abody");
  body.innerHTML=m.text?renderMd(m.text):"";
  const acts=d.querySelector(".mactions");
  if(acts){
    acts.style.display=m.live?"none":"flex";
    acts.querySelector(".btn-good").classList.toggle("good", m.rating==="good");
    acts.querySelector(".btn-bad").classList.toggle("bad", m.rating==="bad");
  }
}
function renderMsgs(){
  const el=document.getElementById("messages");
  const c=chats.find(x=>x.id===curId);
  if(!c||!c.messages.length){
    el.innerHTML=`<div class="empty"><img src="/icon.svg" style="width:64px;height:64px"><h2>Krater Studio</h2><p>Running <b>Qwen4-35B-A3B</b> natively on your RX 7900 XTX with DFlash 2 speculative decoding and vision support.</p></div>`;
    return;
  }
  el.innerHTML="";
  c.messages.forEach((m, idx)=>{
    if(m.role==="user"){
      const d=document.createElement("div");d.className="mu";d.textContent=m.text;
      (m.images||[]).forEach(src=>{
        const im=document.createElement("img");im.src=src;im.title="Click to inspect, copy, or save";
        im.onclick=()=>openLightbox(src);
        im.oncontextmenu=(e)=>{e.preventDefault();openLightbox(src)};
        d.appendChild(im);
      });
      el.appendChild(d);
    } else {
      el.appendChild(buildAiCard(m, idx));
    }
  });
  el.scrollTop=el.scrollHeight;
}

function attachImage(e){
  for(const f of e.target.files){const r=new FileReader();r.onload=()=>{pendingImgs.push(r.result);renderPendingImgs()};r.readAsDataURL(f)}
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
  for(const f of (e.dataTransfer?.files || [])){
    if(f.type.startsWith("image/")){
      const r=new FileReader();r.onload=()=>{pendingImgs.push(r.result);renderPendingImgs();toast("Image attached!")};r.readAsDataURL(f);
    }
  }
});
function renderPendingImgs(){
  const el=document.getElementById("imgPrev");el.innerHTML="";
  pendingImgs.forEach((src,idx)=>{const im=document.createElement("img");im.src=src;im.title="Click to remove";im.onclick=()=>{pendingImgs.splice(idx,1);renderPendingImgs()};el.appendChild(im)});
}
const promptEl = document.getElementById("prompt");
promptEl.addEventListener("input", ()=>{promptEl.style.height="40px";promptEl.style.height=Math.min(promptEl.scrollHeight,180)+"px"});
promptEl.addEventListener("paste",e=>{
  for(const it of (e.clipboardData?.items||[])){
    if(it.type.startsWith("image/")){const r=new FileReader();r.onload=()=>{pendingImgs.push(r.result);renderPendingImgs()};r.readAsDataURL(it.getAsFile())}
  }
});
promptEl.addEventListener("keydown",e=>{if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();sendMsg()}});
function stopGen(){if(abortCtrl){abortCtrl.abort();abortCtrl=null}}

async function sendMsg(){
  const text=promptEl.value.trim();
  if(!text&&!pendingImgs.length) return;
  // "Send Now": if already streaming, abort the current response cleanly and immediately send the new prompt
  if(abortCtrl){
    abortCtrl.abort();
    abortCtrl=null;
    await new Promise(r=>setTimeout(r,40));
  }
  const c=getCur();
  if(!c.messages.length) c.title=(text||"Image chat").slice(0,34);
  c.messages.push({role:"user",text,images:[...pendingImgs]});
  promptEl.value="";promptEl.style.height="40px";pendingImgs=[];renderPendingImgs();
  await runGeneration(c);
}

async function runGeneration(c){
  const isAgent = (appMode === "agent");
  if(isAgent && !workspaceDir){
    toast("Set a Workspace folder first to use Agent Mode!");
    return;
  }
  const aiMsg={role:"assistant",model:curModel,text:"",thinking:"",meta:"",status:"Preparing...",live:true,thinkSec:null,workSec:null,rating:null,toolLogs:[]};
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

  const apiMsgs=[];
  if(isAgent){
    apiMsgs.push({
      role: "system",
      content: `You are Krater Studio's local autonomous coding agent working inside workspace: ${workspaceDir}.\nUse the provided tools (list_files, search_files, read_file, write_file, edit_file, run_command) to inspect files, write/edit code, and run build & test commands to verify your work before giving your final answer. Never modify files the user told you to leave untouched.`
    });
  }
  c.messages.slice(0,-1).forEach(m=>{
    if(m.role==="user"&&m.images?.length){
      apiMsgs.push({role:"user",content:[{type:"text",text:m.text||"Describe this image."},...m.images.map(u=>({type:"image_url",image_url:{url:u}}))]});
    } else if(m.role==="assistant" && m.toolLogs?.length){
      const logSummary = m.toolLogs.slice(-40).map(t => `- ${t.summary}`).join("\n");
      const combined = (m.text || "").trim() + `\n\n[Completed tool actions in this turn:\n${logSummary}\n]`;
      apiMsgs.push({role:"assistant", content: combined.trim()});
    } else {
      apiMsgs.push({role:m.role,content:m.text||""});
    }
  });

  const myCtrl=new AbortController();
  abortCtrl=myCtrl;
  document.getElementById("stopBtn").style.display="inline-block";
  document.getElementById("sendBtn").textContent="Send Now ↵";
  const t0=performance.now();
  let tFirst=null, tThinkStart=null, totalToks=0, totalGenMs=0;

  const waitTimer = setInterval(()=>{
    if(!tFirst && aiMsg.live){
      const sec=((performance.now()-t0)/1000).toFixed(1);
      aiMsg.status = sec > 2.0 ? `Loading model into VRAM... (${sec}s)` : `Starting... (${sec}s)`;
      schedulePatch();
    }
  }, 250);

  const MAX_STEPS = !isAgent ? 1 : (maxAgentSteps === 0 ? 10000 : maxAgentSteps);
  let hitStepLimit = false;
  let loopStopped = false;
  const recentToolSigs = [];
  try{
    for(let step=0; step<MAX_STEPS; step++){
      const body={model:curModel,messages:apiMsgs,stream:true,stream_options:{include_usage:true},reasoning_effort:thinkingOn?"high":"none"};
      if(!thinkingOn) body.chat_template_kwargs={enable_thinking:false};
      if(isAgent && agentTools.length){
        body.tools = (searxEnabled && webSearchTool) ? [...agentTools, webSearchTool] : agentTools;
      }

      // Prevent hitting 128K context wall during huge multi-file agent runs by compacting very old tool outputs
      const totalChars = apiMsgs.reduce((acc, x) => acc + (typeof x.content === "string" ? x.content.length : 1000), 0);
      if (isAgent && totalChars > 320000) {
        let toolIdx = 0;
        const toolIndices = apiMsgs.map((x, idx) => x.role === "tool" ? idx : -1).filter(idx => idx >= 0);
        const keepRecent = new Set(toolIndices.slice(-8));
        for (const idx of toolIndices) {
          if (!keepRecent.has(idx) && typeof apiMsgs[idx].content === "string" && apiMsgs[idx].content.length > 600) {
            apiMsgs[idx].content = apiMsgs[idx].content.slice(0, 450) + "\n... [earlier tool output compacted to save context]";
          }
        }
      }

      const res=await apiFetch("/api/chat",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body),signal:myCtrl.signal});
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
          if(j.usage?.completion_tokens) stepToks=j.usage.completion_tokens;
          const d=j.choices?.[0]?.delta;
          if(d){
            const rc=d.reasoning_content||d.reasoning||"";
            const ct=d.content||"";
            if(rc||ct){
              const now=performance.now();
              if(!tFirst) tFirst=now;
              if(!stepFirst) stepFirst=now;
              stepLast=now; stepChunks++; aiMsg.status="";
              if(rc){
                if(!tThinkStart) tThinkStart=now;
                aiMsg.thinking+=rc;
                aiMsg.thinkSec=((now-tThinkStart)/1000).toFixed(1);
              }
              if(ct){stepText+=ct; aiMsg.text+=ct;}
              const dt=Math.max((now-stepFirst)/1000,0.05);
              const ttft=((tFirst-t0)/1000).toFixed(2);
              const tps=((stepToks||stepChunks)/dt).toFixed(0);
              aiMsg.meta=`⚡ ${tps} tok/s · TTFT ${ttft}s`;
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
      }
      const stepFinalToks = stepToks || stepChunks;
      totalToks += stepFinalToks;
      if(stepFirst) totalGenMs += Math.max((stepLast||performance.now())-stepFirst, 10);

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
        const logEntry={name:tc.function.name, summary:`Running ${tc.function.name}...`, output:"", ok:true, running:true};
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
          }),
          signal: myCtrl.signal,
        });
        const tj = await tr.json();
        logEntry.ok = !!tj.ok;
        logEntry.summary = tj.summary || tc.function.name;
        logEntry.output = tj.output || "";
        logEntry.running = false;
        schedulePatch();

        apiMsgs.push({role:"tool", tool_call_id:tc.id, content:tj.output || ""});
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
      aiMsg.meta=`⚡ ${tps} tok/s · ${totalToks} tok${stepNote} · TTFT ${ttft}s`;
      document.getElementById("fSpeed").textContent=`${tps} tok/s`;
      document.getElementById("fSpeed").style.color="var(--ok)";
    }
  }catch(err){
    if(err.name==="AbortError"){if(!aiMsg.text && !aiMsg.thinking && !aiMsg.toolLogs.length) aiMsg.meta="Stopped"}
    else aiMsg.text+=`\n[Error: ${err.message}]`;
  }finally{
    clearInterval(waitTimer);
    aiMsg.live=false;aiMsg.status="";
    aiMsg.workSec=((performance.now()-t0)/1000).toFixed(1);
    if(abortCtrl===myCtrl){
      abortCtrl=null;
      document.getElementById("stopBtn").style.display="none";
      document.getElementById("sendBtn").textContent="Send ↵";
    }
    saveChats();
    if(aiCard && aiCard.isConnected) patchAiCard(aiCard, aiMsg);
    else renderMsgs();
  }
}

async function freeVram(){toast("Unloading model from VRAM...");const r=await apiFetch("/api/unload",{method:"POST"});toast(r.ok?"VRAM freed!":"Could not unload");pollStatus()}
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
    document.getElementById("fDot").classList.toggle("off",!d.krater_active);
    document.getElementById("fState").textContent=d.krater_active?"Online":"Stopped";
    const vtxt=`${d.vram_used_gib} / ${d.vram_total_gib} GiB`;
    document.getElementById("fVram").textContent=vtxt;
    document.getElementById("hwVram").textContent=vtxt;
    document.getElementById("hwFill").style.width=d.vram_total_gib?`${Math.min(100,(d.vram_used_gib/d.vram_total_gib)*100)}%`:"0%";
    document.getElementById("fTemp").textContent=`${d.temp_c??"--"}°C`;
    document.getElementById("fProf").textContent=d.gpu_profile;
    document.getElementById("fCpu").textContent=d.cpu_governor;
    document.getElementById("hwGpu").textContent=`${d.temp_c??"--"}°C · ${d.gpu_profile}`;
    document.getElementById("hwCpu").textContent=d.cpu_governor;
    document.getElementById("hwKrater").textContent=d.krater_active?"● Online":"● Stopped";
    document.getElementById("hwOc").textContent=d.opencode_active?"● Online":"● Not running";
    document.getElementById("agentSt").textContent=d.opencode_active?"● Online":"● Not running";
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

function renderBenchBoard(){
  const el=document.getElementById("benchBoard");
  if(!el) return;
  if(!benchHistory.length){
    el.innerHTML=`<p style="font-size:12px;color:var(--dim)">No benchmark runs recorded yet. Click <b>Quick Bench</b> (~15s) or <b>Full 25K Bench</b> (~60s).</p>`;
    return;
  }
  const rows = benchHistory.slice(0, 10).map(r =>
    `<tr><td><b>${esc(r.model)}</b></td><td>${esc(r.mode)}</td><td style="color:var(--ok);font-weight:700">${esc(r.write_avg)}</td><td>${esc(r.read_tps)}</td><td>${esc(r.when)}</td></tr>`
  ).join("");
  el.innerHTML=`<div class="abody"><table><thead><tr><th>Preset</th><th>Mode</th><th>Write Avg</th><th>Read (25K)</th><th>Time</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}
async function runBenchmark(mode){
  const b1=document.getElementById("benchBtn"), b2=document.getElementById("benchFullBtn"), out=document.getElementById("benchOut");
  b1.disabled=true; b2.disabled=true;
  out.style.display="block";
  out.textContent=`Running ${mode} benchmark on ${curModel}...\n`;
  try{
    const r = await apiFetch("/api/benchmark", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({model: curModel, mode}),
    });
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
  }catch(err){
    out.textContent += "\nError: " + err.message;
  }finally{
    b1.disabled=false; b2.disabled=false;
  }
}

async function loadTools(){
  try{
    const r=await apiFetch("/api/tools");
    if(r.ok){const d=await r.json();agentTools=d.tools||[];webSearchTool=d.web_search_tool||null;}
  }catch(_){}
}
document.getElementById("wsInput").value = workspaceDir;
renderStepBtn();
renderSearx();
renderBenchBoard();
const bmInit=document.getElementById("benchModel");if(bmInit) bmInit.textContent=curModel;
setMode(appMode);
renderPresets();loadModels();loadTools();renderHist();renderMsgs();pollStatus();setInterval(pollStatus,2500);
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
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'",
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
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self._add_security_headers()
        self.send_header("Content-Type", "application/json")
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
            self._send_json(stats)
        elif self.path == "/api/tools":
            if not self._check_csrf():
                return
            self._send_json({"tools": TOOL_SCHEMAS, "web_search_tool": WEB_SEARCH_SCHEMA})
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
        else:
            self.send_error(404)

    def do_POST(self):
        if not self._check_csrf():
            return
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/chat":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_CHAT_BODY_BYTES:
                self._send_json({"error": "invalid payload size"}, 413)
                return
            body = self.rfile.read(length)
            conn = http.client.HTTPConnection(KRATER_HOST, KRATER_PORT, timeout=600)
            try:
                conn.request("POST", "/v1/chat/completions", body=body, headers={"Content-Type": "application/json"})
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
                if not model or any(c in model for c in " ;&|$`"):
                    self._send_json({"ok": False, "error": "invalid model name"}, 400)
                    return
                repo_root = HERE.parent.parent
                venv_py = repo_root / ".venv/bin/python"
                py_bin = str(venv_py) if venv_py.exists() else sys.executable
                bench_py = repo_root / "krater/bench.py"
                cmd = [py_bin, str(bench_py), model, "--url", f"http://{KRATER_HOST}:{KRATER_PORT}"]
                if mode == "quick":
                    cmd += ["--what", "write", "--tokens", "180"]
                proc = subprocess.run(cmd, cwd=str(repo_root), capture_output=True, text=True, timeout=300)
                out = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
                import re as _re
                wm = _re.search(r"write\s+AVERAGE\s+\d+\s+tokens\s+([\d.]+)\s+tok/s", out)
                rm = _re.search(r"read\s+\d+\s+tokens\s+([\d.]+)\s+tok/s", out)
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
                if not isinstance(args, dict):
                    args = {}
                result = execute_tool(ws, name, args, searx_url=searx)
                self._send_json(result)
            except Exception as exc:
                self._send_json({"ok": False, "summary": "tool error", "output": str(exc)}, 400)
        elif parsed.path == "/api/feedback":
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 65536:
                self._send_json({"error": "invalid payload"}, 400)
                return
            try:
                entry = json.loads(self.rfile.read(length).decode("utf-8"))
                fb_dir = Path.home() / ".config/krater"
                fb_dir.mkdir(parents=True, exist_ok=True)
                fb_file = fb_dir / "feedback.jsonl"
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
