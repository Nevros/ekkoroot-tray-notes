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
    "theme": "dark",
}

file_lock = threading.RLock()
config_lock = threading.RLock()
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


# === NATIVE KDE PLASMA TRAY + COLLAPSIBLE WEBKIT2 DRAWER ===
def run_gtk_tray(host: str, port: int, start_open: bool = False) -> None:
    global tray_status_callback, unread_ai_count
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("AyatanaAppIndicator3", "0.1")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import AyatanaAppIndicator3, Gdk, GLib, Gtk, WebKit2

    url = f"http://{host}:{port}/"
    icon_path = str(ASSETS_DIR / "ekkoroot-icon-64.png")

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

    def position_near_bottom_right() -> None:
        try:
            display = Gdk.Display.get_default()
            mon = display.get_primary_monitor() or display.get_monitor(0)
            geo = mon.get_workarea()
            w, h = win.get_size()
            win.move(geo.x + geo.width - w - 14, geo.y + geo.height - h - 14)
        except Exception:
            pass

    def toggle_window(*_args: Any) -> None:
        global unread_ai_count
        if win.get_visible():
            win.hide()
        else:
            unread_ai_count = 0
            update_indicator_label()
            webview.evaluate_javascript("if (window.refreshAll) refreshAll();", -1, None, None, None, None, None)
            win.show_all()
            position_near_bottom_right()
            win.present()

    def on_delete_event(_w: Any, _ev: Any) -> bool:
        win.hide()
        return True  # Collapse back to tray instead of quitting!

    def on_key_press(_w: Any, ev: Any) -> bool:
        if ev.keyval == Gdk.KEY_Escape:
            win.hide()
            return True
        return False

    win.connect("delete-event", on_delete_event)
    win.connect("key-press-event", on_key_press)

    indicator = AyatanaAppIndicator3.Indicator.new(
        "ekkoroot-tray-notes",
        icon_path,
        AyatanaAppIndicator3.IndicatorCategory.APPLICATION_STATUS,
    )
    indicator.set_status(AyatanaAppIndicator3.IndicatorStatus.ACTIVE)
    indicator.set_title("EkkoRoot Morning Notes")

    menu = Gtk.Menu()

    mi_toggle = Gtk.MenuItem(label="☀️ Show / Hide Morning Notes")
    mi_toggle.connect("activate", toggle_window)
    menu.append(mi_toggle)

    mi_open_md = Gtk.MenuItem(label="📝 Open Raw Morning-Notes.md")
    mi_open_md.connect("activate", lambda *_: subprocess.Popen(["xdg-open", str(get_notes_path())]))
    menu.append(mi_open_md)

    mi_browser = Gtk.MenuItem(label="🌐 Open in Browser")
    mi_browser.connect("activate", lambda *_: subprocess.Popen(["xdg-open", url]))
    menu.append(mi_browser)

    menu.append(Gtk.SeparatorMenuItem())

    mi_quit = Gtk.MenuItem(label="✕ Quit Tray Notes")
    mi_quit.connect("activate", lambda *_: Gtk.main_quit())
    menu.append(mi_quit)

    menu.show_all()
    indicator.set_menu(menu)
    indicator.set_secondary_activate_target(mi_toggle)

    def update_indicator_label() -> bool:
        if unread_ai_count > 0:
            indicator.set_label(f" {unread_ai_count}", "99")
        else:
            indicator.set_label("", "")
        return False

    tray_status_callback = lambda: GLib.idle_add(update_indicator_label)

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
        position_near_bottom_right()

    Gtk.main()


def main() -> None:
    parser = argparse.ArgumentParser(description="EkkoRoot Tray Notes — Collapsible Taskbar Notes & AI Listener")
    parser.add_argument("--headless", action="store_true", help="Run HTTP AI/Notes API without GTK tray window")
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
