#!/usr/bin/env python3
"""
EkkoRoot Tray Notes — Collapsible Taskbar Morning Board & Universal AI Notes Listener
Crafted by EkkoRoot Works (MIT License)

Zero third-party pip dependencies! Uses Python stdlib + native Linux GTK3 / AyatanaAppIndicator3 / WebKit2.
- Backed by a clean plain-text Markdown file (e.g. ~/Documents/Morning-Notes.md)
- Listens on a local HTTP API so ANY AI, script, or agent can read & add notes
- Optionally syncs two-way with a remote Board API (e.g. Astral Sanctuary Command Board)
- Connects to ANY Ollama or OpenAI-compatible AI endpoint (local or remote) for Morning Briefs
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
UI_DIR = APP_DIR / "ui"
ASSETS_DIR = APP_DIR / "assets"
CONFIG_PATH = APP_DIR / "config.json"
EXAMPLE_CONFIG_PATH = APP_DIR / "config.example.json"

DEFAULT_SECTIONS = [
    "Morning / Today",
    "From Gemmie & AI",
    "Ideas & Later",
]

DEFAULT_CONFIG: dict[str, Any] = {
    "notes_file": str(Path.home() / "Documents" / "Morning-Notes.md"),
    "listen_host": "127.0.0.1",
    "listen_port": 8765,
    "api_token": "",
    "board_sync_enabled": False,
    "board_url": "",
    "board_author": "Echo",
    "ai_provider": "ollama",  # 'cli' | 'ollama' | 'openai'
    "ai_endpoint_url": "http://127.0.0.1:11434",
    "ai_model": "qwen3.5:9b",
    "ai_api_key": "",
    "ai_cli_cmd": "agy -p --output-format text --disable-slash-commands --print-timeout 60s",
    "tray_left_click": "quick_entry",       # 'quick_entry' | 'toggle_full' | 'open_markdown' | 'ai_brief' | 'voice_note'
    "tray_double_click": "toggle_full",     # 'toggle_full' | 'quick_entry' | 'open_markdown' | 'ai_brief' | 'voice_note'
    "tray_double_click_ms": 280,
    "stt_provider": "faster_whisper",       # 'faster_whisper' | 'openai_whisper'
    "stt_python": "",                       # Python binary with faster-whisper (auto-detected if blank)
    "stt_model": "base.en",
    "stt_endpoint_url": "",                 # Optional OpenAI-compatible /v1/audio/transcriptions URL
    "theme": "dark",
}

file_lock = threading.RLock()
config_lock = threading.RLock()
voice_lock = threading.RLock()
voice_state: dict[str, Any] = {"proc": None, "wav": "/tmp/ekkoroot_voice.wav", "recording": False}
unread_ai_count = 0
last_seen_mtime = 0.0
tray_status_callback = None


def now_hm() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def load_config() -> dict[str, Any]:
    with config_lock:
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        if CONFIG_PATH.exists():
            try:
                saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    cfg.update(saved)
            except Exception:
                pass
        else:
            CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        return cfg


def save_config(patch: dict[str, Any]) -> dict[str, Any]:
    with config_lock:
        cfg = load_config()
        for k in DEFAULT_CONFIG:
            if k in patch:
                cfg[k] = patch[k]
        cfg["listen_port"] = int(cfg.get("listen_port") or 8765)
        cfg["board_sync_enabled"] = bool(cfg.get("board_sync_enabled"))
        cfg["tray_double_click_ms"] = max(150, min(800, int(cfg.get("tray_double_click_ms") or 280)))
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        return cfg


def get_notes_path() -> Path:
    cfg = load_config()
    p = Path(os.path.expanduser(cfg.get("notes_file") or DEFAULT_CONFIG["notes_file"]))
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        starter = (
            "# Morning Notes & Shared AI Board\n"
            "*Plain Markdown — editable by you, Gemmie, and any local or remote AI.*\n\n"
            "## Morning / Today\n"
            "- [ ] Review morning checklist & stretch\n\n"
            "## From Gemmie & AI\n"
            "- [ ] *(Gemmie)* Welcome! Any AI or script can add notes here via file edit or `POST /api/notes`.\n\n"
            "## Ideas & Later\n"
            "- [ ] Jot down spontaneous ideas anytime\n"
        )
        p.write_text(starter, encoding="utf-8")
    return p


def _note_id(section: str, idx: int, text: str) -> str:
    raw = f"{section}::{idx}::{text}".encode("utf-8", errors="ignore")
    return hashlib.sha1(raw).hexdigest()[:10]


def parse_markdown_notes(md: str) -> tuple[str, list[dict[str, Any]]]:
    """Parse Markdown headings (## Section) and task bullets (- [ ] / - [x] / - text) cleanly."""
    preamble_lines: list[str] = []
    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for raw_line in md.splitlines():
        line = raw_line.rstrip()
        m_sec = re.match(r"^##\s+(.+?)\s*$", line)
        if m_sec:
            current = {"name": m_sec.group(1).strip(), "items": [], "extra_lines": []}
            sections.append(current)
            continue
        if current is None:
            preamble_lines.append(line)
            continue

        m_chk = re.match(r"^\s*[-*]\s+\[([ xX])\]\s+(.+)$", line)
        m_bul = re.match(r"^\s*[-*]\s+(.+)$", line)
        if m_chk:
            done = m_chk.group(1).lower() == "x"
            body = m_chk.group(2).strip()
            author = ""
            m_auth = re.match(r"^\*\(([^)]+)\)\*\s*(.+)$", body)
            if m_auth:
                author = m_auth.group(1).strip()
                body = m_auth.group(2).strip()
            idx = len(current["items"])
            current["items"].append({
                "id": _note_id(current["name"], idx, body),
                "section": current["name"],
                "done": done,
                "author": author,
                "text": body,
            })
        elif m_bul:
            body = m_bul.group(1).strip()
            idx = len(current["items"])
            current["items"].append({
                "id": _note_id(current["name"], idx, body),
                "section": current["name"],
                "done": False,
                "author": "",
                "text": body,
            })
        elif line.strip():
            current["extra_lines"].append(line)

    # Ensure core default sections always exist cleanly
    existing_lower = {s["name"].lower() for s in sections}
    for dsec in DEFAULT_SECTIONS:
        if dsec.lower() not in existing_lower:
            sections.append({"name": dsec, "items": [], "extra_lines": []})

    preamble = "\n".join(preamble_lines).strip()
    if not preamble:
        preamble = "# Morning Notes & Shared AI Board\n*Plain Markdown — editable by you, Gemmie, and any local or remote AI.*"
    return preamble, sections


def serialize_markdown_notes(preamble: str, sections: list[dict[str, Any]]) -> str:
    out = [preamble.strip(), ""]
    for sec in sections:
        out.append(f"## {sec['name']}")
        for extra in sec.get("extra_lines") or []:
            out.append(extra)
        for it in sec["items"]:
            mark = "x" if it.get("done") else " "
            auth = f"*({it['author']})* " if it.get("author") else ""
            out.append(f"- [{mark}] {auth}{it['text']}")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def read_notes_state() -> dict[str, Any]:
    with file_lock:
        p = get_notes_path()
        raw = p.read_text(encoding="utf-8")
        preamble, sections = parse_markdown_notes(raw)
        open_count = sum(1 for s in sections for it in s["items"] if not it["done"])
        return {
            "notes_file": str(p),
            "mtime": p.stat().st_mtime,
            "open_count": open_count,
            "unread_ai": unread_ai_count,
            "sections": sections,
            "markdown": raw,
        }


def add_note_item(section_name: str, text: str, author: str = "", done: bool = False) -> dict[str, Any]:
    global unread_ai_count
    clean_text = text.strip().replace("\n", " ")
    if not clean_text:
        raise ValueError("Note text cannot be empty")
    sec_target = (section_name or "Morning / Today").strip()
    clean_author = author.strip()[:32]

    with file_lock:
        p = get_notes_path()
        preamble, sections = parse_markdown_notes(p.read_text(encoding="utf-8"))
        sec = next((s for s in sections if s["name"].lower() == sec_target.lower()), None)
        if sec is None:
            sec = {"name": sec_target, "items": [], "extra_lines": []}
            sections.append(sec)
        new_item = {
            "id": _note_id(sec["name"], len(sec["items"]), clean_text),
            "section": sec["name"],
            "done": bool(done),
            "author": clean_author,
            "text": clean_text,
        }
        sec["items"].append(new_item)
        p.write_text(serialize_markdown_notes(preamble, sections), encoding="utf-8")

    if clean_author and clean_author.lower() not in ("echo", "me", "user"):
        unread_ai_count += 1
        notify_tray_badge()
    return new_item


def patch_note_item(note_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
    with file_lock:
        p = get_notes_path()
        preamble, sections = parse_markdown_notes(p.read_text(encoding="utf-8"))
        found = None
        for sec in sections:
            for it in sec["items"]:
                if it["id"] == note_id:
                    if "done" in patch:
                        it["done"] = bool(patch["done"])
                    if "text" in patch and str(patch["text"]).strip():
                        it["text"] = str(patch["text"]).strip().replace("\n", " ")
                    if "author" in patch:
                        it["author"] = str(patch["author"]).strip()[:32]
                    found = it
                    break
            if found:
                break
        if not found:
            return None
        p.write_text(serialize_markdown_notes(preamble, sections), encoding="utf-8")
        return found


def delete_note_item(note_id: str) -> bool:
    with file_lock:
        p = get_notes_path()
        preamble, sections = parse_markdown_notes(p.read_text(encoding="utf-8"))
        removed = False
        for sec in sections:
            before = len(sec["items"])
            sec["items"] = [it for it in sec["items"] if it["id"] != note_id]
            if len(sec["items"]) != before:
                removed = True
                break
        if removed:
            p.write_text(serialize_markdown_notes(preamble, sections), encoding="utf-8")
        return removed


def clear_done_items() -> int:
    with file_lock:
        p = get_notes_path()
        preamble, sections = parse_markdown_notes(p.read_text(encoding="utf-8"))
        cleared = 0
        for sec in sections:
            kept = [it for it in sec["items"] if not it["done"]]
            cleared += len(sec["items"]) - len(kept)
            sec["items"] = kept
        if cleared:
            p.write_text(serialize_markdown_notes(preamble, sections), encoding="utf-8")
        return cleared


# === OPTIONAL REMOTE BOARD SYNC (E.G. BIFROST SANCTUARY COMMAND BOARD) ===
def http_json(url: str, method: str = "GET", payload: dict[str, Any] | None = None,
              headers: dict[str, str] | None = None, timeout: float = 4.0) -> Any:
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def fetch_board_messages() -> dict[str, Any]:
    cfg = load_config()
    if not cfg.get("board_sync_enabled") or not (cfg.get("board_url") or "").strip():
        return {"enabled": False, "online": False, "messages": [], "pending_proposals": 0}
    base = cfg["board_url"].rstrip("/")
    try:
        data = http_json(f"{base}/api/messages?status=open&limit=25", timeout=3.0)
        return {
            "enabled": True,
            "online": True,
            "board_url": base,
            "messages": data.get("messages", []),
            "pending_proposals": data.get("pending_proposals", 0),
        }
    except Exception as e:
        return {"enabled": True, "online": False, "board_url": base, "error": str(e), "messages": [], "pending_proposals": 0}


def post_to_board(text: str, author: str = "", kind: str = "todo", title: str = "") -> dict[str, Any]:
    cfg = load_config()
    base = (cfg.get("board_url") or "").rstrip("/")
    if not cfg.get("board_sync_enabled") or not base:
        return {"ok": False, "error": "Board sync not enabled"}
    payload = {
        "author": author or cfg.get("board_author") or "Echo",
        "kind": kind,
        "title": title[:120] if title else text[:60],
        "body": text[:4000],
    }
    return http_json(f"{base}/api/messages", method="POST", payload=payload, timeout=4.0)


def patch_board_message(mid: int, status: str) -> dict[str, Any]:
    cfg = load_config()
    base = (cfg.get("board_url") or "").rstrip("/")
    if not cfg.get("board_sync_enabled") or not base:
        return {"ok": False, "error": "Board sync not enabled"}
    return http_json(f"{base}/api/messages/{mid}", method="PATCH", payload={"status": status}, timeout=4.0)


# === UNIVERSAL AI ENDPOINT CONNECTOR (CLI / GEMMIE, OLLAMA, OR ANY OPENAI-COMPATIBLE API!) ===
def ask_configured_ai(prompt: str, add_as_note: bool = False) -> dict[str, Any]:
    cfg = load_config()
    provider = (cfg.get("ai_provider") or "ollama").lower()
    endpoint = (cfg.get("ai_endpoint_url") or "").rstrip("/")
    model = (cfg.get("ai_model") or "qwen3.5:9b").strip()
    api_key = (cfg.get("ai_api_key") or "").strip()
    cli_cmd = (cfg.get("ai_cli_cmd") or "").strip()

    state = read_notes_state()
    board = fetch_board_messages()
    board_summary = "\n".join(
        f"- [{m.get('author','?')}/{m.get('kind','chat')}] {m.get('title','')}: {m.get('body','')[:140]}"
        for m in (board.get("messages") or [])[:8]
    )

    sys_msg = (
        "You are a helpful, concise AuDHD-friendly morning assistant inside EkkoRoot Tray Notes. "
        "Keep answers short, warm, and scannable (max 5 crisp bullets, plain text)."
    )
    user_msg = (
        f"Current Morning Notes Markdown:\n{state['markdown']}\n\n"
        + (f"Synced Board Messages:\n{board_summary}\n\n" if board_summary else "")
        + f"User request: {prompt}"
    )

    try:
        if provider == "cli":
            if not cli_cmd:
                return {"ok": False, "error": "No AI CLI command configured in Settings (e.g. agy -p --output-format text)"}
            argv = shlex.split(cli_cmd)
            argv[0] = os.path.expanduser(argv[0])
            full_prompt = f"{sys_msg}\n\n{user_msg}"
            # If '{prompt}' placeholder is present, replace it; otherwise append prompt as final arg
            if "{prompt}" in argv:
                argv = [full_prompt if a == "{prompt}" else a for a in argv]
            else:
                argv.append(full_prompt)
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=95, shell=False)
            reply = (proc.stdout or "").strip()
            if proc.returncode != 0 and not reply:
                err_txt = (proc.stderr or f"exit code {proc.returncode}").strip()[:300]
                return {"ok": False, "error": f"AI CLI error: {err_txt}"}
            label = Path(argv[0]).name
            if label in ("agy", "gemini"):
                label = "Gemmie"
            if add_as_note and reply:
                first_line = reply.splitlines()[0].lstrip("-*• ").strip()[:240]
                add_note_item("From Gemmie & AI", first_line, author=label)
            return {"ok": True, "model": label, "reply": reply or "(No response text returned)"}

        if not endpoint:
            return {"ok": False, "error": "No AI endpoint URL configured in Settings"}

        headers: dict[str, str] = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        if provider == "ollama":
            url = endpoint if endpoint.endswith("/api/chat") else f"{endpoint}/api/chat"
            resp = http_json(
                url,
                method="POST",
                payload={
                    "model": model,
                    "stream": False,
                    "messages": [
                        {"role": "system", "content": sys_msg},
                        {"role": "user", "content": user_msg},
                    ],
                },
                headers=headers,
                timeout=90.0,
            )
            reply = (resp.get("message") or {}).get("content", "").strip()
        else:
            url = endpoint if endpoint.endswith("/chat/completions") else f"{endpoint}/v1/chat/completions"
            resp = http_json(
                url,
                method="POST",
                payload={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": sys_msg},
                        {"role": "user", "content": user_msg},
                    ],
                },
                headers=headers,
                timeout=90.0,
            )
            choices = resp.get("choices") or []
            reply = ((choices[0].get("message") or {}).get("content", "") if choices else "").strip()

        if add_as_note and reply:
            first_line = reply.splitlines()[0].lstrip("-*• ").strip()[:240]
            add_note_item("From Gemmie & AI", first_line, author=model.split(":")[0])
        return {"ok": True, "model": model, "reply": reply}
    except Exception as e:
        return {"ok": False, "error": f"AI error ({provider}): {e}"}


def notify_tray_badge() -> None:
    if tray_status_callback:
        try:
            tray_status_callback()
        except Exception:
            pass


# === LOCAL VOICE DICTATION (PIPEWIRE / ALSA + CPU FASTER-WHISPER OR OPENAI WHISPER API) ===
def find_stt_python(cfg: dict[str, Any]) -> str:
    custom = os.path.expanduser((cfg.get("stt_python") or "").strip())
    if custom and Path(custom).is_file():
        return custom
    for cand in (
        Path.home() / "open-webui-env" / "venv" / "bin" / "python3",
        Path.home() / "rembg-env" / "bin" / "python3",
        Path(sys.executable),
    ):
        if cand.is_file():
            return str(cand)
    return sys.executable


def start_voice_recording() -> dict[str, Any]:
    with voice_lock:
        if voice_state["recording"] and voice_state["proc"] is not None:
            return {"ok": True, "recording": True}
        wav = voice_state["wav"]
        try:
            Path(wav).unlink(missing_ok=True)
        except Exception:
            pass

        if shutil.which("pw-record"):
            cmd = ["pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", wav]
        elif shutil.which("parecord"):
            cmd = ["parecord", "--rate=16000", "--channels=1", "--format=s16le", "--file-format=wav", wav]
        elif shutil.which("arecord"):
            cmd = ["arecord", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "wav", wav]
        else:
            return {"ok": False, "error": "No Linux mic recorder found (install pipewire-utils / alsa-utils)"}

        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        voice_state["proc"] = proc
        voice_state["recording"] = True
        return {"ok": True, "recording": True, "recorder": cmd[0]}


def stop_voice_and_transcribe() -> dict[str, Any]:
    with voice_lock:
        proc = voice_state.get("proc")
        wav = voice_state["wav"]
        voice_state["proc"] = None
        voice_state["recording"] = False

    if proc is not None:
        try:
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                proc.kill()

    wav_path = Path(wav)
    if not wav_path.exists() or wav_path.stat().st_size < 1000:
        return {"ok": False, "error": "No audio captured — check your microphone input"}

    cfg = load_config()
    provider = (cfg.get("stt_provider") or "faster_whisper").lower()
    model = (cfg.get("stt_model") or "base.en").strip()

    if provider == "openai_whisper" and (cfg.get("stt_endpoint_url") or "").strip():
        try:
            # Lightweight multipart/form-data upload using stdlib only
            url = cfg["stt_endpoint_url"].rstrip("/")
            if not url.endswith("/audio/transcriptions"):
                url = f"{url}/v1/audio/transcriptions"
            boundary = "----EkkoRootVoiceBoundary987654"
            audio_bytes = wav_path.read_bytes()
            parts = [
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n{model}\r\n".encode(),
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"note.wav\"\r\nContent-Type: audio/wav\r\n\r\n".encode()
                + audio_bytes + b"\r\n",
                f"--{boundary}--\r\n".encode(),
            ]
            body = b"".join(parts)
            hdrs = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
            if (cfg.get("ai_api_key") or "").strip():
                hdrs["Authorization"] = f"Bearer {cfg['ai_api_key'].strip()}"
            req = urllib.request.Request(url, data=body, headers=hdrs, method="POST")
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return {"ok": True, "text": (data.get("text") or "").strip(), "model": model}
        except Exception as e:
            return {"ok": False, "error": f"Whisper API error: {e}"}

    stt_py = find_stt_python(cfg)
    helper = str(APP_DIR / "stt_helper.py")
    try:
        res = subprocess.run([stt_py, helper, str(wav_path), model], capture_output=True, text=True, timeout=120)
        lines = [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip().startswith("{")]
        if lines:
            return json.loads(lines[-1])
        err = (res.stderr or res.stdout or "Unknown STT failure").strip()[:300]
        return {"ok": False, "error": err}
    except Exception as e:
        return {"ok": False, "error": f"Voice transcription error: {e}"}


# === LOCAL HTTP API & WEB UI SERVER ===
class NotesRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return  # quiet background server

    def _send_json(self, code: int, obj: Any) -> None:
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, PUT, DELETE, OPTIONS")
        self.end_headers()
        self.wfile.write(raw)

    def _send_bytes(self, code: int, raw: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        ln = int(self.headers.get("Content-Length", "0") or "0")
        if ln <= 0:
            return {}
        return json.loads(self.rfile.read(ln).decode("utf-8"))

    def _check_auth(self) -> bool:
        cfg = load_config()
        tok = (cfg.get("api_token") or "").strip()
        if not tok:
            return True
        auth = (self.headers.get("Authorization") or "").strip()
        if auth == f"Bearer {tok}" or self.headers.get("X-API-Token") == tok:
            return True
        # Always allow local UI origin requests without token if coming from localhost webview
        host = (self.client_address[0] or "")
        if host in ("127.0.0.1", "::1") and self.headers.get("X-Ekko-UI") == "1":
            return True
        self._send_json(401, {"ok": False, "error": "Invalid or missing Bearer token"})
        return False

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-API-Token, X-Ekko-UI")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, PUT, DELETE, OPTIONS")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            self._send_bytes(200, (UI_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
            return
        if path == "/assets/ekkoroot-icon.svg":
            self._send_bytes(200, (ASSETS_DIR / "ekkoroot-icon.svg").read_bytes(), "image/svg+xml")
            return
        if path == "/api/health":
            st = read_notes_state()
            self._send_json(200, {"ok": True, "open_count": st["open_count"], "unread_ai": unread_ai_count})
            return

        if not self._check_auth():
            return

        if path == "/api/notes":
            st = read_notes_state()
            if (qs.get("format") or [""])[0] == "markdown":
                self._send_bytes(200, st["markdown"].encode("utf-8"), "text/markdown; charset=utf-8")
                return
            self._send_json(200, st)
            return
        if path == "/api/board":
            self._send_json(200, fetch_board_messages())
            return
        if path == "/api/config":
            self._send_json(200, {"config": load_config()})
            return

        self._send_json(404, {"ok": False, "error": "Not found"})

    def do_POST(self) -> None:
        global unread_ai_count
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if not self._check_auth():
            return
        try:
            body = self._read_json()
        except Exception:
            self._send_json(400, {"ok": False, "error": "Invalid JSON"})
            return

        if path in ("/api/notes", "/api/webhook"):
            text = str(body.get("text") or body.get("body") or body.get("message") or "").strip()
            if not text:
                self._send_json(400, {"ok": False, "error": "Missing 'text' field"})
                return
            author = str(body.get("author") or ("AI" if path == "/api/webhook" else "")).strip()
            default_sec = "From Gemmie & AI" if (author and author.lower() not in ("echo", "me")) else "Morning / Today"
            section = str(body.get("section") or default_sec).strip()
            item = add_note_item(section, text, author=author, done=bool(body.get("done", False)))
            board_res = None
            if body.get("sync_board"):
                try:
                    board_res = post_to_board(text, author=author or "Echo", kind=str(body.get("kind") or "todo"))
                except Exception as e:
                    board_res = {"ok": False, "error": str(e)}
            self._send_json(200, {"ok": True, "item": item, "board": board_res, "state": read_notes_state()})
            return

        if path == "/api/notes/clear-done":
            n = clear_done_items()
            self._send_json(200, {"ok": True, "cleared": n, "state": read_notes_state()})
            return

        if path == "/api/notes/mark-read":
            unread_ai_count = 0
            notify_tray_badge()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/notes/open-file":
            p = get_notes_path()
            subprocess.Popen(["xdg-open", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._send_json(200, {"ok": True, "path": str(p)})
            return

        if path == "/api/board/post":
            text = str(body.get("body") or body.get("text") or "").strip()
            if not text:
                self._send_json(400, {"ok": False, "error": "Empty message"})
                return
            try:
                res = post_to_board(text, author=str(body.get("author") or ""), kind=str(body.get("kind") or "todo"), title=str(body.get("title") or ""))
                self._send_json(200, {"ok": True, "result": res})
            except Exception as e:
                self._send_json(502, {"ok": False, "error": str(e)})
            return

        if path == "/api/ai/ask":
            prompt = str(body.get("prompt") or "Give me a short, encouraging morning brief & top 3 priorities from my notes!").strip()
            res = ask_configured_ai(prompt, add_as_note=bool(body.get("add_as_note", False)))
            self._send_json(200 if res.get("ok") else 502, res)
            return

        if path == "/api/voice/start":
            res = start_voice_recording()
            self._send_json(200 if res.get("ok") else 500, res)
            return

        if path == "/api/voice/stop":
            res = stop_voice_and_transcribe()
            self._send_json(200 if res.get("ok") else 500, res)
            return

        self._send_json(404, {"ok": False, "error": "Not found"})

    def do_PATCH(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if not self._check_auth():
            return
        try:
            body = self._read_json()
        except Exception:
            self._send_json(400, {"ok": False, "error": "Invalid JSON"})
            return

        m_note = re.match(r"^/api/notes/([a-f0-9]+)$", path)
        if m_note:
            updated = patch_note_item(m_note.group(1), body)
            if not updated:
                self._send_json(404, {"ok": False, "error": "Note not found"})
                return
            self._send_json(200, {"ok": True, "item": updated, "state": read_notes_state()})
            return

        m_board = re.match(r"^/api/board/(\d+)$", path)
        if m_board:
            try:
                res = patch_board_message(int(m_board.group(1)), str(body.get("status") or "done"))
                self._send_json(200, {"ok": True, "result": res})
            except Exception as e:
                self._send_json(502, {"ok": False, "error": str(e)})
            return

        self._send_json(404, {"ok": False, "error": "Not found"})

    def do_PUT(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if not self._check_auth():
            return
        if parsed.path == "/api/config":
            try:
                body = self._read_json()
                cfg = save_config(body)
                self._send_json(200, {"ok": True, "config": cfg})
            except Exception as e:
                self._send_json(400, {"ok": False, "error": str(e)})
            return
        self._send_json(404, {"ok": False, "error": "Not found"})

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if not self._check_auth():
            return
        m_note = re.match(r"^/api/notes/([a-f0-9]+)$", parsed.path)
        if m_note:
            ok = delete_note_item(m_note.group(1))
            self._send_json(200 if ok else 404, {"ok": ok, "state": read_notes_state()})
            return
        self._send_json(404, {"ok": False, "error": "Not found"})


def start_http_server(host: str, port: int) -> ThreadingHTTPServer:
    ThreadingHTTPServer.allow_reuse_address = True
    srv = ThreadingHTTPServer((host, port), NotesRequestHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


# === NATIVE KDE PLASMA StatusNotifierItem (LEFT-CLICK, DOUBLE-CLICK & RIGHT-CLICK) + QUICK ENTRY ===
SNI_INTROSPECTION_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="IconPixmap" type="a(iiay)" access="read"/>
    <property name="WindowId" type="u" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <method name="ContextMenu">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Activate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg name="x" type="i" direction="in"/>
      <arg name="y" type="i" direction="in"/>
    </method>
    <method name="Scroll">
      <arg name="delta" type="i" direction="in"/>
      <arg name="orientation" type="s" direction="in"/>
    </method>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewToolTip"/>
    <signal name="NewStatus">
      <arg name="status" type="s"/>
    </signal>
  </interface>
</node>
"""


def png_to_sni_argb32(png_path: str) -> list[tuple[int, int, bytes]]:
    """Convert a PNG icon into KDE StatusNotifierItem network-byte-order ARGB32 pixmap list."""
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf

    pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(png_path, 48, 48, True)
    if not pb.get_has_alpha():
        pb = pb.add_alpha(False, 0, 0, 0)
    w, h = pb.get_width(), pb.get_height()
    stride = pb.get_rowstride()
    raw = pb.get_pixels()
    out = bytearray(w * h * 4)
    pos = 0
    for y in range(h):
        row_off = y * stride
        for x in range(w):
            p = row_off + x * 4
            # RGBA -> ARGB (big-endian / network byte order)
            out[pos] = raw[p + 3]
            out[pos + 1] = raw[p]
            out[pos + 2] = raw[p + 1]
            out[pos + 3] = raw[p + 2]
            pos += 4
    return [(w, h, bytes(out))]


def run_gtk_tray(host: str, port: int, start_open: bool = False) -> None:
    global tray_status_callback, unread_ai_count
    import gi
    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import Gdk, Gio, GLib, Gtk, WebKit2

    url = f"http://{host}:{port}/"
    icon_path = str(ASSETS_DIR / "ekkoroot-icon-64.png")

    # Clean dark styling for native GTK Quick-Entry popup & Right-Click tray menu
    css = Gtk.CssProvider()
    css.load_from_data(b"""
        window.ekko-popup {
            background-color: #0f172a;
            color: #eef4ff;
            border: 1px solid #38f2d8;
            border-radius: 10px;
        }
        window.ekko-popup entry, window.ekko-popup combobox button {
            background: #091020;
            color: #eef4ff;
            border: 1px solid #334155;
            border-radius: 6px;
            padding: 5px 8px;
        }
        window.ekko-popup button.ekko-save {
            background: #f5c26b;
            color: #0b1020;
            font-weight: bold;
            border-radius: 6px;
            padding: 5px 12px;
        }
        window.ekko-popup button.ekko-menu-btn {
            background: transparent;
            color: #eef4ff;
            border: none;
            border-radius: 6px;
            padding: 7px 12px;
        }
        window.ekko-popup button.ekko-menu-btn:hover {
            background: #1e293b;
            color: #38f2d8;
        }
        window.ekko-popup label.ekko-title {
            color: #f5c26b;
            font-weight: bold;
        }
    """)
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    # 1. Main Full Collapsible Notes Drawer Window
    win = Gtk.Window(title="EkkoRoot Morning Notes")
    win.set_default_size(450, 660)
    win.set_size_request(360, 420)
    win.set_resizable(True)
    win.set_icon_from_file(icon_path)
    win.set_skip_taskbar_hint(True)
    win.set_keep_above(True)

    webview = WebKit2.WebView()
    webview.set_hexpand(True)
    webview.set_vexpand(True)
    settings = webview.get_settings()
    settings.set_enable_developer_extras(False)
    webview.load_uri(url)
    win.add(webview)

    def position_near_bottom_right(wobj: Gtk.Window, margin: int = 14) -> None:
        try:
            display = Gdk.Display.get_default()
            mon = display.get_primary_monitor() or display.get_monitor(0)
            geo = mon.get_workarea()
            w, h = wobj.get_size()
            wobj.move(geo.x + geo.width - w - margin, geo.y + geo.height - h - margin)
        except Exception:
            pass

    def toggle_full_window(force_show: bool = False) -> None:
        global unread_ai_count
        hide_menu_popup()
        if win.get_visible() and not force_show:
            win.hide()
        else:
            unread_ai_count = 0
            refresh_sni_tooltip()
            webview.evaluate_javascript("if (window.refreshAll) refreshAll();", -1, None, None, None, None, None)
            win.show_all()
            position_near_bottom_right(win)
            win.present()

    def trigger_ai_brief() -> None:
        toggle_full_window(force_show=True)
        GLib.timeout_add(250, lambda: (
            webview.evaluate_javascript("document.getElementById('btnAiBrief')?.click();", -1, None, None, None, None, None),
            False,
        )[1])

    def open_raw_md() -> None:
        hide_menu_popup()
        subprocess.Popen(["xdg-open", str(get_notes_path())], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    win.connect("delete-event", lambda *_: (win.hide(), True)[1])
    win.connect("key-press-event", lambda _w, ev: (win.hide(), True)[1] if ev.keyval == Gdk.KEY_Escape else False)

    # 2. Snappy Native Quick-Entry Note Popup (Default Single Left-Click!)
    quick_win = Gtk.Window(title="Quick Note — EkkoRoot")
    quick_win.get_style_context().add_class("ekko-popup")
    quick_win.set_decorated(False)
    quick_win.set_resizable(False)
    quick_win.set_default_size(410, 128)
    quick_win.set_skip_taskbar_hint(True)
    quick_win.set_keep_above(True)
    quick_win.set_icon_from_file(icon_path)

    qbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    qbox.set_border_width(12)

    qhead = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    qlbl = Gtk.Label(label="⚡ Quick Note (Enter to Save · Esc to Close)")
    qlbl.get_style_context().add_class("ekko-title")
    qlbl.set_xalign(0.0)
    qopen_full = Gtk.Button(label="Full Window ↗")
    qopen_full.get_style_context().add_class("ekko-menu-btn")
    qopen_full.connect("clicked", lambda *_: (quick_win.hide(), toggle_full_window(force_show=True)))
    qhead.pack_start(qlbl, True, True, 0)
    qhead.pack_end(qopen_full, False, False, 0)
    qbox.pack_start(qhead, False, False, 0)

    qentry = Gtk.Entry()
    qentry.set_placeholder_text("Type a quick thought or morning task...")
    qbox.pack_start(qentry, False, False, 0)

    qfoot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    qsec = Gtk.ComboBoxText()
    qboard = Gtk.CheckButton(label="Board")
    qmic = Gtk.Button(label="🎙️")
    qmic.set_tooltip_text("Click to record voice dictation (click again to transcribe)")
    qmic.get_style_context().add_class("ekko-menu-btn")
    qsave = Gtk.Button(label="Save")
    qsave.get_style_context().add_class("ekko-save")
    qfoot.pack_start(qsec, True, True, 0)
    qfoot.pack_start(qboard, False, False, 0)
    qfoot.pack_end(qsave, False, False, 0)
    qfoot.pack_end(qmic, False, False, 0)
    qbox.pack_start(qfoot, False, False, 0)
    quick_win.add(qbox)

    qvoice_on = {"active": False}

    def toggle_quick_mic(*_args: Any) -> None:
        if not qvoice_on["active"]:
            res = start_voice_recording()
            if not res.get("ok"):
                qentry.set_placeholder_text(res.get("error", "Mic unavailable"))
                return
            qvoice_on["active"] = True
            qmic.set_label("⏹️ Rec...")
            qlbl.set_text("🎙️ Listening... click ⏹️ when done speaking")
        else:
            qvoice_on["active"] = False
            qmic.set_label("⏳")
            qlbl.set_text("⏳ Transcribing locally on CPU...")

            def _worker() -> None:
                res = stop_voice_and_transcribe()

                def _apply() -> bool:
                    qmic.set_label("🎙️")
                    qlbl.set_text("⚡ Quick Note (Enter to Save · Esc to Close)")
                    if res.get("ok") and res.get("text"):
                        cur = qentry.get_text().strip()
                        qentry.set_text((cur + " " + res["text"]).strip())
                        qentry.grab_focus()
                        qentry.set_position(-1)
                    elif not res.get("ok"):
                        qlbl.set_text(f"⚠️ {res.get('error', 'Dictation failed')[:50]}")
                    return False

                GLib.idle_add(_apply)

            threading.Thread(target=_worker, daemon=True).start()

    qmic.connect("clicked", toggle_quick_mic)

    def submit_quick_note(*_args: Any) -> None:
        txt = qentry.get_text().strip()
        if not txt:
            quick_win.hide()
            return
        sec = qsec.get_active_text() or "Morning / Today"
        add_note_item(sec, txt)
        if qboard.get_active():
            threading.Thread(target=lambda: post_to_board(txt, kind="todo"), daemon=True).start()
        qentry.set_text("")
        quick_win.hide()
        webview.evaluate_javascript("if (window.refreshAll) refreshAll();", -1, None, None, None, None, None)

    qsave.connect("clicked", submit_quick_note)
    qentry.connect("activate", submit_quick_note)
    quick_win.connect("key-press-event", lambda _w, ev: (quick_win.hide(), True)[1] if ev.keyval == Gdk.KEY_Escape else False)
    quick_win.connect("delete-event", lambda *_: (quick_win.hide(), True)[1])

    def toggle_quick_entry() -> None:
        hide_menu_popup()
        if quick_win.get_visible():
            quick_win.hide()
            return
        cfg = load_config()
        st = read_notes_state()
        qsec.remove_all()
        for s in st["sections"]:
            qsec.append_text(s["name"])
        qsec.set_active(0)
        qboard.set_visible(bool(cfg.get("board_sync_enabled")))
        qboard.set_active(False)
        qentry.set_text("")
        quick_win.show_all()
        if not cfg.get("board_sync_enabled"):
            qboard.hide()
        position_near_bottom_right(quick_win)
        quick_win.present()
        qentry.grab_focus()

    # 3. Wayland-Proof Right-Click Context Menu Window (Same Clean Actions!)
    menu_win = Gtk.Window(title="EkkoRoot Tray Menu")
    menu_win.get_style_context().add_class("ekko-popup")
    menu_win.set_decorated(False)
    menu_win.set_resizable(False)
    menu_win.set_skip_taskbar_hint(True)
    menu_win.set_keep_above(True)

    mbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    mbox.set_border_width(6)

    def hide_menu_popup() -> None:
        if menu_win.get_visible():
            menu_win.hide()

    def add_menu_item(label: str, cb: Any) -> None:
        b = Gtk.Button(label=label)
        b.get_style_context().add_class("ekko-menu-btn")
        b.get_child().set_xalign(0.0)
        b.connect("clicked", lambda *_: (hide_menu_popup(), cb()))
        mbox.pack_start(b, False, False, 0)

    add_menu_item("⚡ Quick-Entry Note", toggle_quick_entry)
    add_menu_item("☀️ Show / Hide Morning Notes", lambda: toggle_full_window())
    add_menu_item("✨ Ask AI Morning Brief", trigger_ai_brief)
    add_menu_item("📝 Open Raw Morning-Notes.md", open_raw_md)
    add_menu_item("🌐 Open in Browser", lambda: subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    mbox.pack_start(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), False, False, 4)
    add_menu_item("✕ Quit Tray Notes", Gtk.main_quit)
    menu_win.add(mbox)
    menu_win.connect("focus-out-event", lambda *_: (menu_win.hide(), False)[1])
    menu_win.connect("key-press-event", lambda _w, ev: (menu_win.hide(), True)[1] if ev.keyval == Gdk.KEY_Escape else False)

    def show_context_menu(x: int = 0, y: int = 0) -> None:
        if menu_win.get_visible():
            menu_win.hide()
            return
        menu_win.show_all()
        position_near_bottom_right(menu_win)
        menu_win.present()

    # Action dispatcher (reads user-modifiable Settings dynamically!)
    def run_tray_action(action_name: str) -> None:
        act = (action_name or "quick_entry").lower()
        if act == "quick_entry":
            toggle_quick_entry()
        elif act == "voice_note":
            if not quick_win.get_visible():
                toggle_quick_entry()
            if not qvoice_on["active"]:
                toggle_quick_mic()
        elif act == "toggle_full":
            toggle_full_window()
        elif act == "open_markdown":
            open_raw_md()
        elif act == "ai_brief":
            trigger_ai_brief()
        else:
            toggle_quick_entry()

    # Single vs. Double Left-Click Detector!
    click_timer_id = {"id": None}

    def on_tray_left_click() -> None:
        cfg = load_config()
        delay_ms = int(cfg.get("tray_double_click_ms") or 280)
        if click_timer_id["id"] is not None:
            # Second click within window -> DOUBLE CLICK!
            GLib.source_remove(click_timer_id["id"])
            click_timer_id["id"] = None
            run_tray_action(cfg.get("tray_double_click") or "toggle_full")
            return

        def fire_single() -> bool:
            click_timer_id["id"] = None
            run_tray_action(load_config().get("tray_left_click") or "quick_entry")
            return False

        click_timer_id["id"] = GLib.timeout_add(delay_ms, fire_single)

    # 4. Register Native KDE StatusNotifierItem on Session D-Bus (with AyatanaAppIndicator3 fallback!)
    sni_state = {"bus": None, "reg_id": 0, "fallback_ind": None}
    icon_pixmap = png_to_sni_argb32(icon_path)

    def refresh_sni_tooltip() -> bool:
        if sni_state["bus"]:
            try:
                sni_state["bus"].emit_signal(None, "/StatusNotifierItem", "org.kde.StatusNotifierItem", "NewToolTip", None)
                sni_state["bus"].emit_signal(None, "/StatusNotifierItem", "org.kde.StatusNotifierItem", "NewStatus", GLib.Variant("(s)", ("NeedsAttention" if unread_ai_count > 0 else "Active",)))
            except Exception:
                pass
        elif sni_state["fallback_ind"]:
            sni_state["fallback_ind"].set_label(f" {unread_ai_count}" if unread_ai_count > 0 else "", "99")
        return False

    def setup_native_sni() -> bool:
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            node_info = Gio.DBusNodeInfo.new_for_xml(SNI_INTROSPECTION_XML)
            iface_info = node_info.interfaces[0]

            def on_method_call(_conn, _sender, _path, _iface, method, params, invocation):
                if method == "Activate":
                    GLib.idle_add(on_tray_left_click)
                elif method == "SecondaryActivate":
                    GLib.idle_add(lambda: toggle_full_window())
                elif method == "ContextMenu":
                    x, y = params.unpack() if params else (0, 0)
                    GLib.idle_add(lambda: show_context_menu(x, y))
                invocation.return_value(None)

            def on_get_prop(_conn, _sender, _path, _iface, prop):
                if prop == "Category":
                    return GLib.Variant("s", "ApplicationStatus")
                if prop == "Id":
                    return GLib.Variant("s", "ekkoroot-tray-notes")
                if prop == "Title":
                    return GLib.Variant("s", "EkkoRoot Morning Notes")
                if prop == "Status":
                    return GLib.Variant("s", "NeedsAttention" if unread_ai_count > 0 else "Active")
                if prop == "IconName":
                    return GLib.Variant("s", "ekkoroot-icon-64")
                if prop == "IconThemePath":
                    return GLib.Variant("s", str(ASSETS_DIR))
                if prop == "IconPixmap":
                    return GLib.Variant("a(iiay)", icon_pixmap)
                if prop == "WindowId":
                    return GLib.Variant("u", 0)
                if prop == "ItemIsMenu":
                    return GLib.Variant("b", False)
                if prop == "ToolTip":
                    sub = f"{unread_ai_count} new AI note(s) · Click: Quick Note · Double-click: Full Drawer" if unread_ai_count > 0 else "Click: Quick Note · Double-click: Full Drawer · Right-click: Menu"
                    return GLib.Variant("(sa(iiay)ss)", ("", [], "EkkoRoot Morning Notes", sub))
                return None

            reg_id = bus.register_object("/StatusNotifierItem", iface_info, on_method_call, on_get_prop, None)
            unique_name = bus.get_unique_name()
            bus.call_sync(
                "org.kde.StatusNotifierWatcher",
                "/StatusNotifierWatcher",
                "org.kde.StatusNotifierWatcher",
                "RegisterStatusNotifierItem",
                GLib.Variant("(s)", (unique_name,)),
                None,
                Gio.DBusCallFlags.NONE,
                3000,
                None,
            )
            sni_state["bus"] = bus
            sni_state["reg_id"] = reg_id
            print("[EkkoRoot Tray Notes] Native KDE StatusNotifierItem active (1-click, 2-click & right-click ready!)")
            return True
        except Exception as e:
            print(f"[EkkoRoot Tray Notes] Native SNI unavailable ({e}), falling back to AyatanaAppIndicator3")
            return False

    if not setup_native_sni():
        gi.require_version("AyatanaAppIndicator3", "0.1")
        from gi.repository import AyatanaAppIndicator3
        ind = AyatanaAppIndicator3.Indicator.new("ekkoroot-tray-notes", icon_path, AyatanaAppIndicator3.IndicatorCategory.APPLICATION_STATUS)
        ind.set_status(AyatanaAppIndicator3.IndicatorStatus.ACTIVE)
        gtk_menu = Gtk.Menu()
        for lbl, fn in [
            ("⚡ Quick-Entry Note", toggle_quick_entry),
            ("☀️ Show / Hide Morning Notes", lambda: toggle_full_window()),
            ("📝 Open Raw Morning-Notes.md", open_raw_md),
            ("✕ Quit Tray Notes", Gtk.main_quit),
        ]:
            mi = Gtk.MenuItem(label=lbl)
            mi.connect("activate", lambda *_, f=fn: f())
            gtk_menu.append(mi)
        gtk_menu.show_all()
        ind.set_menu(gtk_menu)
        sni_state["fallback_ind"] = ind

    tray_status_callback = lambda: GLib.idle_add(refresh_sni_tooltip)

    # Watch Morning-Notes.md for external edits (by Gemmie, Claude, Kate, scripts)
    def poll_file_changes() -> bool:
        global last_seen_mtime
        try:
            p = get_notes_path()
            mt = p.stat().st_mtime
            if last_seen_mtime and mt > last_seen_mtime and win.get_visible():
                webview.evaluate_javascript("if (window.refreshAll) refreshAll();", -1, None, None, None, None, None)
            last_seen_mtime = mt
        except Exception:
            pass
        return True

    GLib.timeout_add_seconds(2, poll_file_changes)
    signal.signal(signal.SIGINT, lambda *_: Gtk.main_quit())

    if start_open:
        win.show_all()
        position_near_bottom_right(win)

    Gtk.main()


def main() -> None:
    parser = argparse.ArgumentParser(description="EkkoRoot Tray Notes — Collapsible Taskbar Notes & AI Listener")
    parser.add_argument("--headless", action="store_true", help="Run HTTP AI/Notes API without GTK tray window")
    parser.add_argument("--foreground", action="store_true", help="Stay attached to terminal instead of detaching")
    parser.add_argument("--open", action="store_true", help="Open the notes drawer immediately on launch")
    parser.add_argument("--port", type=int, default=0, help="Override HTTP listen port")
    args = parser.parse_args()

    cfg = load_config()
    get_notes_path()  # ensure starter Markdown file exists
    host = cfg.get("listen_host") or "127.0.0.1"
    port = args.port or int(cfg.get("listen_port") or 8765)

    srv = start_http_server(host, port)
    print(f"[EkkoRoot Tray Notes] Listening on http://{host}:{port} -> {get_notes_path()}")

    if args.headless:
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            srv.shutdown()
    else:
        run_gtk_tray(host, port, start_open=args.open)
        srv.shutdown()


if __name__ == "__main__":
    main()
