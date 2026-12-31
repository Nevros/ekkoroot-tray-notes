#!/usr/bin/env python3
"""
EkkoRoot Tray Notes v1.1 — Collapsible Taskbar Morning Board, Accomplished Log,
Recurring Reminders, Local Voice Dictation, Android PWA Auto-Sync & Universal AI Listener.
Crafted by EkkoRoot Works (MIT License)

Zero third-party pip dependencies! Uses Python stdlib + native Linux GTK3 / KDE StatusNotifierItem / WebKit2.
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
import socket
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

import v12_store
import crypto_notes

APP_DIR = Path(__file__).resolve().parent
UI_DIR = APP_DIR / "ui"
ASSETS_DIR = APP_DIR / "assets"
CONFIG_PATH = APP_DIR / "config.json"
REMINDERS_PATH = APP_DIR / "reminders.json"

DEFAULT_SECTIONS = list(v12_store.RHYTHM_SECTIONS)

DEFAULT_CONFIG: dict[str, Any] = {
    "notes_file": str(Path.home() / "Documents" / "Morning-Notes.md"),
    "user1_name": "Me",
    "user2_name": "Partner",
    "listen_host": "127.0.0.1",             # Set to "0.0.0.0" to allow Home WiFi / Tailscale Android PWA sync!
    "listen_port": 8765,
    "api_token": "",
    "board_sync_enabled": False,
    "board_url": "",
    "board_author": "User",
    "ai_provider": "ollama",                # 'cli' | 'ollama' | 'openai'
    "ai_cli_cmd": "agy -p --output-format text --disable-slash-commands --print-timeout 60s",
    "ai_endpoint_url": "http://127.0.0.1:11434",
    "ai_model": "qwen3.5:9b",
    "ai_api_key": "",
    "tray_left_click": "quick_entry",       # 'quick_entry' | 'toggle_full' | 'open_markdown' | 'ai_brief' | 'voice_note'
    "tray_double_click": "toggle_full",     # 'toggle_full' | 'quick_entry' | 'open_markdown' | 'ai_brief' | 'voice_note'
    "tray_double_click_ms": 280,
    "stt_provider": "faster_whisper",       # 'faster_whisper' | 'openai_whisper'
    "stt_python": "",
    "stt_model": "base.en",
    "stt_endpoint_url": "",
    "phone_push_enabled": False,
    "phone_push_provider": "ntfy",          # 'ntfy' | 'webhook'
    "phone_push_url": "",                   # e.g. https://ntfy.sh/your-private-topic or http://192.168.1.100:8090/notes
    "phone_push_token": "",
    "quiet_hours_enabled": True,
    "quiet_start": "23:00",
    "quiet_end": "08:00",
    "theme": "dark",
}

DEFAULT_REMINDERS: list[dict[str, Any]] = [
    {
        "id": "rem-water",
        "title": "Drink Water",
        "message": "Quick hydration check! Take a few sips of water.",
        "mode": "interval",         # 'interval' | 'daily'
        "every_min": 45,
        "daily_time": "09:00",
        "enabled": True,
        "notify_phone": False,
        "last_fired": 0.0,
        "last_fired_date": "",
    },
    {
        "id": "rem-stretch",
        "title": "Stretch & Posture Check",
        "message": "Drop your shoulders, unclench your jaw, and look away from the screen for 20s.",
        "mode": "interval",
        "every_min": 90,
        "daily_time": "12:00",
        "enabled": False,
        "notify_phone": False,
        "last_fired": 0.0,
        "last_fired_date": "",
    },
]

file_lock = threading.RLock()
config_lock = threading.RLock()
reminders_lock = threading.RLock()
voice_lock = threading.RLock()
voice_state: dict[str, Any] = {"proc": None, "wav": "/tmp/ekkoroot_voice.wav", "recording": False}
unread_ai_count = 0
last_seen_mtime = 0.0
tray_status_callback = None


def now_date() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def now_hm() -> str:
    return datetime.now().strftime("%H:%M")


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
        cfg["phone_push_enabled"] = bool(cfg.get("phone_push_enabled"))
        cfg["quiet_hours_enabled"] = bool(cfg.get("quiet_hours_enabled"))
        cfg["tray_double_click_ms"] = max(150, min(800, int(cfg.get("tray_double_click_ms") or 280)))
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        return cfg


def get_notes_path(board: str = "user1") -> Path:
    cfg = load_config()
    return v12_store.get_board_notes_path(cfg, board)


def get_accomplished_path() -> Path:
    notes_p = get_notes_path("user1")
    acc_p = notes_p.with_name(f"{notes_p.stem}-Accomplished.md")
    if not acc_p.exists():
        acc_p.write_text(
            "# Accomplished Log — Things You Knocked Out!\n"
            "*Auto-recorded by EkkoRoot Tray Notes whenever you check off a task.*\n\n",
            encoding="utf-8",
        )
    return acc_p


def _note_id(section: str, idx: int, text: str) -> str:
    raw = f"{section}::{idx}::{text}".encode("utf-8", errors="ignore")
    return hashlib.sha1(raw).hexdigest()[:10]


def parse_markdown_notes(md: str) -> tuple[str, list[dict[str, Any]]]:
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


# === ACCOMPLISHED LOG (PLAIN MARKDOWN GROUPED BY DATE) ===
def parse_accomplished(md: str) -> list[dict[str, Any]]:
    days: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for raw in md.splitlines():
        line = raw.rstrip()
        m_d = re.match(r"^##\s+(\d{4}-\d{2}-\d{2})\s*$", line)
        if m_d:
            cur = {"date": m_d.group(1), "items": []}
            days.append(cur)
            continue
        if cur is None:
            continue
        m_it = re.match(r"^\s*[-*]\s+\[[xX]\]\s+(?:\[(\d{2}:\d{2})\]\s+)?(.+)$", line)
        if m_it:
            tm = m_it.group(1) or ""
            body = m_it.group(2).strip()
            author = ""
            m_auth = re.match(r"^\*\(([^)]+)\)\*\s*(.+)$", body)
            if m_auth:
                author = m_auth.group(1).strip()
                body = m_auth.group(2).strip()
            idx = len(cur["items"])
            cur["items"].append({
                "id": _note_id(cur["date"], idx, body),
                "date": cur["date"],
                "time": tm,
                "author": author,
                "text": body,
            })
    return days


def serialize_accomplished(days: list[dict[str, Any]]) -> str:
    out = [
        "# Accomplished Log — Things You Knocked Out!",
        "*Auto-recorded by EkkoRoot Tray Notes whenever you check off a task.*",
        "",
    ]
    for d in days:
        if not d["items"]:
            continue
        out.append(f"## {d['date']}")
        for it in d["items"]:
            tm = f"[{it['time']}] " if it.get("time") else ""
            auth = f"*({it['author']})* " if it.get("author") else ""
            out.append(f"- [x] {tm}{auth}{it['text']}")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def record_accomplished(text: str, author: str = "") -> None:
    clean = text.strip().replace("\n", " ")
    if not clean:
        return
    today = now_date()
    tm = now_hm()
    with file_lock:
        p = get_accomplished_path()
        days = parse_accomplished(p.read_text(encoding="utf-8"))
        day = next((d for d in days if d["date"] == today), None)
        if day is None:
            day = {"date": today, "items": []}
            days.insert(0, day)
        # Deduplicate same win on same day
        if any(it["text"].lower() == clean.lower() for it in day["items"]):
            return
        day["items"].insert(0, {
            "id": _note_id(today, len(day["items"]), clean),
            "date": today,
            "time": tm,
            "author": author.strip()[:32],
            "text": clean,
        })
        p.write_text(serialize_accomplished(days), encoding="utf-8")


def read_accomplished_state() -> dict[str, Any]:
    cfg = load_config()
    with file_lock:
        p = get_accomplished_path()
        days = parse_accomplished(p.read_text(encoding="utf-8"))
        for d in days:
            for it in d["items"]:
                m = v12_store.get_accomplished_meta(cfg, it["text"])
                it["attachments"] = m["attachments"]
                it["memory_note"] = m["note"]
        today = now_date()
        today_cnt = sum(len(d["items"]) for d in days if d["date"] == today)
        total_cnt = sum(len(d["items"]) for d in days)
        return {
            "file": str(p),
            "today_count": today_cnt,
            "total_count": total_cnt,
            "days": days,
        }


def find_accomplished_item(acc_id: str) -> dict[str, Any] | None:
    st = read_accomplished_state()
    for d in st["days"]:
        for it in d["items"]:
            if it["id"] == acc_id:
                return it
    return None


def delete_accomplished_item(acc_id: str, restore_to_notes: bool = False) -> dict[str, Any] | None:
    with file_lock:
        p = get_accomplished_path()
        days = parse_accomplished(p.read_text(encoding="utf-8"))
        target = None
        for d in days:
            for i, it in enumerate(d["items"]):
                if it["id"] == acc_id:
                    target = d["items"].pop(i)
                    break
            if target:
                break
        if not target:
            return None
        p.write_text(serialize_accomplished(days), encoding="utf-8")
    if restore_to_notes:
        add_note_item("Morning / Today", target["text"], author=target.get("author", ""), done=False)
    return target


def _board_should_encrypt(cfg: dict[str, Any], board: str, path: Path) -> bool:
    if crypto_notes.is_board_encryption_enabled(cfg, board):
        return True
    try:
        return crypto_notes.is_encrypted_text(path.read_text(encoding="utf-8"))
    except Exception:
        return False


def read_notes_state(board: str = "user1") -> dict[str, Any]:
    cfg = load_config()
    b = v12_store.normalize_board(board)
    with file_lock:
        p = get_notes_path(b)
        raw, encrypted_on_disk = crypto_notes.read_board_markdown(p)
        preamble, sections = parse_markdown_notes(raw)
        goals = v12_store.list_goals(cfg, board="all")
        goal_map = {g["id"]: g["title"] for g in goals}
        for sec in sections:
            for it in sec["items"]:
                meta = v12_store.get_item_meta(cfg, b, it["text"])
                it["goal_id"] = meta["goal_id"]
                it["goal_title"] = goal_map.get(meta["goal_id"], "")
                it["focused"] = bool(meta.get("focused", False))
                it["progress"] = meta["progress"]
                it["attachments"] = meta["attachments"]
            # Pin yellow-focused open items cleanly to the top of each list (stable order)
            sec["items"].sort(key=lambda x: (1 if x["done"] else 0, 0 if (x["focused"] and not x["done"]) else 1))
        open_count = sum(1 for s in sections for it in s["items"] if not it["done"])
        acc = read_accomplished_state()
        lrn = v12_store.list_learning_opportunities(cfg)
        return {
            "board": b,
            "boards": v12_store.get_board_meta(cfg),
            "notes_file": str(p),
            "encrypted": bool(encrypted_on_disk or crypto_notes.is_board_encryption_enabled(cfg, b)),
            "mtime": p.stat().st_mtime,
            "open_count": open_count,
            "today_wins": acc["today_count"],
            "total_wins": acc["total_count"],
            "learning_count": lrn["total_count"],
            "unread_ai": unread_ai_count,
            "sections": sections,
            "goals": goals,
            "markdown": raw,
        }


def toggle_board_encryption(board: str, enable: bool) -> dict[str, Any]:
    cfg = load_config()
    b = v12_store.normalize_board(board)
    with file_lock:
        p = get_notes_path(b)
        plaintext, _ = crypto_notes.read_board_markdown(p)
        crypto_notes.write_board_markdown(p, plaintext, encrypt=bool(enable))
    enc_list = list(cfg.get("encrypted_boards") or [])
    if enable and b not in enc_list:
        enc_list.append(b)
    elif not enable and b in enc_list:
        enc_list.remove(b)
    cfg["encrypted_boards"] = enc_list
    save_config(cfg)
    return {"ok": True, "board": b, "encrypted": bool(enable), "state": read_notes_state(b)}


def find_note_item(note_id: str, board: str = "user1") -> dict[str, Any] | None:
    st = read_notes_state(board)
    for sec in st["sections"]:
        for it in sec["items"]:
            if it["id"] == note_id:
                return it
    return None


def add_note_item(section_name: str, text: str, author: str = "", done: bool = False, board: str = "user1", goal_id: str = "") -> dict[str, Any]:
    global unread_ai_count
    cfg = load_config()
    b = v12_store.normalize_board(board)
    clean_text = text.strip().replace("\n", " ")
    if not clean_text:
        raise ValueError("Note text cannot be empty")
    sec_target = (section_name or "Morning / Today").strip()
    clean_author = author.strip()[:32]

    with file_lock:
        p = get_notes_path(b)
        raw, was_enc = crypto_notes.read_board_markdown(p)
        preamble, sections = parse_markdown_notes(raw)
        sec = next((s for s in sections if s["name"].lower() == sec_target.lower()), None)
        if sec is None:
            sec = {"name": sec_target, "items": [], "extra_lines": []}
            sections.append(sec)
        existing = next((it for it in sec["items"] if it["text"].lower() == clean_text.lower()), None)
        if existing:
            if goal_id:
                v12_store.update_item_meta(cfg, b, clean_text, goal_id=goal_id)
            return existing
        new_item = {
            "id": _note_id(sec["name"], len(sec["items"]), clean_text),
            "section": sec["name"],
            "done": bool(done),
            "author": clean_author,
            "text": clean_text,
        }
        sec["items"].append(new_item)
        crypto_notes.write_board_markdown(
            p, serialize_markdown_notes(preamble, sections),
            encrypt=(was_enc or crypto_notes.is_board_encryption_enabled(cfg, b)),
        )

    if goal_id:
        v12_store.update_item_meta(cfg, b, clean_text, goal_id=goal_id)
    if done:
        record_accomplished(clean_text, author=clean_author)
    if clean_author and clean_author.lower() not in ("echo", "me", "user"):
        unread_ai_count += 1
        notify_tray_badge()
    return new_item


def patch_note_item(note_id: str, patch: dict[str, Any], board: str = "user1") -> dict[str, Any] | None:
    cfg = load_config()
    b = v12_store.normalize_board(board)
    newly_done = False
    with file_lock:
        p = get_notes_path(b)
        raw, was_enc = crypto_notes.read_board_markdown(p)
        preamble, sections = parse_markdown_notes(raw)
        found = None
        for sec in sections:
            for it in sec["items"]:
                if it["id"] == note_id:
                    was_done = bool(it["done"])
                    if "done" in patch:
                        it["done"] = bool(patch["done"])
                        if it["done"] and not was_done:
                            newly_done = True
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
        crypto_notes.write_board_markdown(
            p, serialize_markdown_notes(preamble, sections),
            encrypt=(was_enc or crypto_notes.is_board_encryption_enabled(cfg, b)),
        )
    if "goal_id" in patch and found:
        v12_store.update_item_meta(cfg, b, found["text"], goal_id=str(patch.get("goal_id") or ""))
    if "focused" in patch and found:
        v12_store.update_item_meta(cfg, b, found["text"], focused=bool(patch.get("focused")))
    elif newly_done and found:
        v12_store.update_item_meta(cfg, b, found["text"], focused=False)
    if newly_done and found:
        record_accomplished(found["text"], author=found.get("author", ""))
    if found:
        meta = v12_store.get_item_meta(cfg, b, found["text"])
        found["focused"] = bool(meta.get("focused", False))
    return found


def delete_note_item(note_id: str, board: str = "user1") -> bool:
    cfg = load_config()
    b = v12_store.normalize_board(board)
    with file_lock:
        p = get_notes_path(b)
        raw, was_enc = crypto_notes.read_board_markdown(p)
        preamble, sections = parse_markdown_notes(raw)
        removed = False
        for sec in sections:
            before = len(sec["items"])
            sec["items"] = [it for it in sec["items"] if it["id"] != note_id]
            if len(sec["items"]) != before:
                removed = True
                break
        if removed:
            crypto_notes.write_board_markdown(
                p, serialize_markdown_notes(preamble, sections),
                encrypt=(was_enc or crypto_notes.is_board_encryption_enabled(cfg, b)),
            )
        return removed


def clear_done_items(board: str = "user1") -> int:
    cfg = load_config()
    b = v12_store.normalize_board(board)
    archived: list[tuple[str, str]] = []
    with file_lock:
        p = get_notes_path(b)
        raw, was_enc = crypto_notes.read_board_markdown(p)
        preamble, sections = parse_markdown_notes(raw)
        for sec in sections:
            kept = []
            for it in sec["items"]:
                if it["done"]:
                    archived.append((it["text"], it.get("author", "")))
                else:
                    kept.append(it)
            sec["items"] = kept
        if archived:
            crypto_notes.write_board_markdown(
                p, serialize_markdown_notes(preamble, sections),
                encrypt=(was_enc or crypto_notes.is_board_encryption_enabled(cfg, b)),
            )
    for txt, auth in archived:
        record_accomplished(txt, author=auth)
    return len(archived)


# === RECURRING & TIMED REMINDERS + DESKTOP & PHONE PUSH NOTIFICATIONS ===
def load_reminders() -> list[dict[str, Any]]:
    with reminders_lock:
        if not REMINDERS_PATH.exists():
            REMINDERS_PATH.write_text(json.dumps(DEFAULT_REMINDERS, indent=2), encoding="utf-8")
            return json.loads(json.dumps(DEFAULT_REMINDERS))
        try:
            data = json.loads(REMINDERS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception:
            pass
        return json.loads(json.dumps(DEFAULT_REMINDERS))


def save_reminders(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    with reminders_lock:
        REMINDERS_PATH.write_text(json.dumps(items, indent=2), encoding="utf-8")
        return items


def is_in_quiet_hours(cfg: dict[str, Any]) -> bool:
    if not cfg.get("quiet_hours_enabled"):
        return False
    try:
        sh, sm = [int(x) for x in str(cfg.get("quiet_start", "23:00")).split(":")]
        eh, em = [int(x) for x in str(cfg.get("quiet_end", "08:00")).split(":")]
        now = datetime.now()
        cur = now.hour * 60 + now.minute
        s_m = sh * 60 + sm
        e_m = eh * 60 + em
        if s_m < e_m:
            return s_m <= cur < e_m
        return cur >= s_m or cur < e_m
    except Exception:
        return False


def send_desktop_notification(title: str, body: str) -> bool:
    icon = str(ASSETS_DIR / "ekkoroot-icon-64.png")
    if shutil.which("notify-send"):
        try:
            subprocess.Popen(
                ["notify-send", "-a", "EkkoRoot Morning Notes", "-i", icon, title[:100], body[:300]],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception:
            return False
    return False


def send_phone_push(title: str, body: str, priority: str = "default") -> dict[str, Any]:
    """Push a notification to Android via ntfy (self-hosted or ntfy.sh) OR any generic JSON webhook."""
    cfg = load_config()
    if not cfg.get("phone_push_enabled"):
        return {"ok": False, "error": "Phone Push is disabled in Settings"}
    url = (cfg.get("phone_push_url") or "").strip()
    if not url:
        return {"ok": False, "error": "Set Phone Push URL (e.g. https://ntfy.sh/your-topic) in Settings"}

    provider = (cfg.get("phone_push_provider") or "ntfy").lower()
    token = (cfg.get("phone_push_token") or "").strip()
    try:
        if provider == "ntfy":
            hdrs = {
                "Title": title[:100],
                "Priority": priority,
                "Tags": "sparkles",
            }
            if token:
                hdrs["Authorization"] = f"Bearer {token}"
            req = urllib.request.Request(url, data=body.encode("utf-8"), headers=hdrs, method="POST")
            with urllib.request.urlopen(req, timeout=8) as resp:
                return {"ok": 200 <= resp.status < 300, "status": resp.status}
        else:
            hdrs = {"Content-Type": "application/json"}
            if token:
                hdrs["Authorization"] = f"Bearer {token}"
            payload = json.dumps({"title": title, "message": body, "source": "ekkoroot-tray-notes"}).encode("utf-8")
            req = urllib.request.Request(url, data=payload, headers=hdrs, method="POST")
            with urllib.request.urlopen(req, timeout=8) as resp:
                return {"ok": 200 <= resp.status < 300, "status": resp.status}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def trigger_reminder(rem: dict[str, Any], force: bool = False) -> dict[str, Any]:
    title = f"⏰ {rem.get('title', 'Reminder')}"
    body = rem.get("message") or rem.get("title") or "Time to check in!"
    desk_ok = send_desktop_notification(title, body)
    phone_res = None
    if rem.get("notify_phone") or force:
        cfg = load_config()
        if cfg.get("phone_push_enabled") and (cfg.get("phone_push_url") or "").strip():
            phone_res = send_phone_push(title, body)
    return {"ok": True, "desktop": desk_ok, "phone": phone_res}


def reminder_scheduler_loop() -> None:
    while True:
        time.sleep(20)
        try:
            cfg = load_config()
            if is_in_quiet_hours(cfg):
                continue
            now_ts = time.time()
            today = now_date()
            hm = now_hm()
            rems = load_reminders()
            changed = False
            for r in rems:
                if not r.get("enabled"):
                    continue
                mode = r.get("mode", "interval")
                if mode == "interval":
                    every_sec = max(1, int(r.get("every_min") or 45)) * 60
                    last_f = float(r.get("last_fired") or 0.0)
                    if last_f == 0.0:
                        # Initialize timer cleanly on first boot so it waits 1 full interval
                        r["last_fired"] = now_ts
                        changed = True
                    elif now_ts - last_f >= every_sec:
                        r["last_fired"] = now_ts
                        changed = True
                        trigger_reminder(r)
                elif mode == "daily":
                    target_hm = str(r.get("daily_time") or "09:00").strip()
                    if hm == target_hm and r.get("last_fired_date") != today:
                        r["last_fired_date"] = today
                        r["last_fired"] = now_ts
                        changed = True
                        trigger_reminder(r)
            if changed:
                save_reminders(rems)
        except Exception:
            pass


# === NETWORK INFO HELPER (FOR EASY ANDROID PWA CONNECTION ON HOME WIFI / TAILSCALE) ===
def get_network_urls(port: int) -> list[str]:
    urls: list[str] = []
    try:
        out = subprocess.check_output(["ip", "-4", "-o", "addr", "show"], text=True, timeout=2)
        for line in out.splitlines():
            m = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)/", line)
            if not m:
                continue
            ip = m.group(1)
            if not ip.startswith("127.") and not ip.startswith("172.17.") and not ip.startswith("172.18."):
                u = f"http://{ip}:{port}"
                if u not in urls:
                    urls.append(u)
    except Exception:
        pass
    if not urls:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            urls.append(f"http://{ip}:{port}")
        except Exception:
            pass
    return urls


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
        "author": author or cfg.get("board_author") or "User",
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


# === LOCAL HTTP API, PWA SERVER & ANDROID OFFLINE AUTO-SYNC ===
class NotesRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send_json(self, code: int, obj: Any) -> None:
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-API-Token, X-Ekko-UI")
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
        if path == "/manifest.json":
            self._send_bytes(200, (UI_DIR / "manifest.json").read_bytes(), "application/manifest+json")
            return
        if path == "/sw.js":
            self._send_bytes(200, (UI_DIR / "sw.js").read_bytes(), "application/javascript; charset=utf-8")
            return
        if path == "/assets/ekkoroot-icon.svg":
            self._send_bytes(200, (ASSETS_DIR / "ekkoroot-icon.svg").read_bytes(), "image/svg+xml")
            return
        if path == "/assets/ekkoroot-icon-512.png" and (ASSETS_DIR / "ekkoroot-icon-512.png").exists():
            self._send_bytes(200, (ASSETS_DIR / "ekkoroot-icon-512.png").read_bytes(), "image/png")
            return
        if path == "/assets/ekkoroot-icon-64.png" and (ASSETS_DIR / "ekkoroot-icon-64.png").exists():
            self._send_bytes(200, (ASSETS_DIR / "ekkoroot-icon-64.png").read_bytes(), "image/png")
            return
        if path.startswith("/media/"):
            fname = urllib.parse.unquote(path[len("/media/"):])
            mp = v12_store.resolve_media_file(load_config(), fname)
            if not mp:
                self._send_json(404, {"ok": False, "error": "Media not found"})
                return
            ext = mp.suffix.lower()
            ctype = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}.get(ext, "application/octet-stream")
            self._send_bytes(200, mp.read_bytes(), ctype)
            return
        if path == "/api/health":
            st = read_notes_state("user1")
            self._send_json(200, {"ok": True, "version": "1.3", "open_count": st["open_count"], "today_wins": st["today_wins"], "learning_count": st["learning_count"], "unread_ai": unread_ai_count})
            return

        if not self._check_auth():
            return

        board = (qs.get("board") or ["user1"])[0]
        if path == "/api/notes":
            st = read_notes_state(board)
            if (qs.get("format") or [""])[0] == "markdown":
                self._send_bytes(200, st["markdown"].encode("utf-8"), "text/markdown; charset=utf-8")
                return
            self._send_json(200, st)
            return
        if path == "/api/goals":
            self._send_json(200, {"goals": v12_store.list_goals(load_config(), board=(qs.get("board") or ["all"])[0])})
            return
        if path == "/api/learning":
            self._send_json(200, v12_store.list_learning_opportunities(load_config()))
            return
        if path == "/api/accomplished":
            self._send_json(200, read_accomplished_state())
            return
        if path == "/api/reminders":
            self._send_json(200, {"reminders": load_reminders()})
            return
        if path == "/api/board":
            self._send_json(200, fetch_board_messages())
            return
        if path == "/api/config":
            cfg = load_config()
            self._send_json(200, {"config": cfg, "network_urls": get_network_urls(int(cfg.get("listen_port") or 8765))})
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

        board = str(body.get("board") or (urllib.parse.parse_qs(parsed.query).get("board") or ["user1"])[0])

        if path in ("/api/notes", "/api/webhook"):
            text = str(body.get("text") or body.get("body") or body.get("message") or "").strip()
            if not text:
                self._send_json(400, {"ok": False, "error": "Missing 'text' field"})
                return
            author = str(body.get("author") or ("AI" if path == "/api/webhook" else "")).strip()
            default_sec = "From Gemmie & AI" if (author and author.lower() not in ("echo", "me", "user")) else "Morning / Today"
            section = str(body.get("section") or default_sec).strip()
            goal_id = str(body.get("goal_id") or "").strip()
            item = add_note_item(section, text, author=author, done=bool(body.get("done", False)), board=board, goal_id=goal_id)
            board_res = None
            phone_res = None
            if body.get("sync_board"):
                try:
                    board_res = post_to_board(text, author=author or "User", kind=str(body.get("kind") or "todo"))
                except Exception as e:
                    board_res = {"ok": False, "error": str(e)}
            if body.get("notify_phone"):
                phone_res = send_phone_push(f"Note from {author or 'EkkoRoot'}", text)
            self._send_json(200, {"ok": True, "item": item, "board": board_res, "phone": phone_res, "state": read_notes_state(board)})
            return

        if path == "/api/media":
            try:
                saved = v12_store.save_media_data_url(load_config(), str(body.get("data_url") or ""), label=str(body.get("label") or ""))
                self._send_json(200, {"ok": True, "media": saved})
            except Exception as e:
                self._send_json(400, {"ok": False, "error": str(e)})
            return

        m_prog = re.match(r"^/api/notes/([a-f0-9]+)/progress$", path)
        if m_prog:
            it = find_note_item(m_prog.group(1), board=board)
            if not it:
                self._send_json(404, {"ok": False, "error": "Note not found"})
                return
            meta = v12_store.update_item_meta(
                load_config(), board, it["text"],
                add_progress=str(body.get("text") or ""),
                progress_author=str(body.get("author") or ""),
            )
            self._send_json(200, {"ok": True, "meta": meta, "state": read_notes_state(board)})
            return

        m_nmedia = re.match(r"^/api/notes/([a-f0-9]+)/media$", path)
        if m_nmedia:
            it = find_note_item(m_nmedia.group(1), board=board)
            if not it:
                self._send_json(404, {"ok": False, "error": "Note not found"})
                return
            try:
                cfg = load_config()
                saved = v12_store.save_media_data_url(cfg, str(body.get("data_url") or ""), label=str(body.get("label") or ""))
                meta = v12_store.update_item_meta(cfg, board, it["text"], add_attachment=saved)
                self._send_json(200, {"ok": True, "media": saved, "meta": meta, "state": read_notes_state(board)})
            except Exception as e:
                self._send_json(400, {"ok": False, "error": str(e)})
            return

        m_amedia = re.match(r"^/api/accomplished/([a-f0-9]+)/media$", path)
        if m_amedia:
            it = find_accomplished_item(m_amedia.group(1))
            if not it:
                self._send_json(404, {"ok": False, "error": "Accomplished item not found"})
                return
            try:
                cfg = load_config()
                saved = v12_store.save_media_data_url(cfg, str(body.get("data_url") or ""), label=str(body.get("label") or ""))
                meta = v12_store.attach_to_accomplished(cfg, it["text"], attachment=saved)
                self._send_json(200, {"ok": True, "media": saved, "meta": meta, "accomplished": read_accomplished_state()})
            except Exception as e:
                self._send_json(400, {"ok": False, "error": str(e)})
            return

        if path == "/api/goals":
            try:
                g = v12_store.create_goal(
                    load_config(),
                    str(body.get("title") or ""),
                    board=str(body.get("board") or "shared"),
                    why=str(body.get("why") or ""),
                    target_date=str(body.get("target_date") or ""),
                )
                self._send_json(200, {"ok": True, "goal": g, "goals": v12_store.list_goals(load_config(), board="all")})
            except Exception as e:
                self._send_json(400, {"ok": False, "error": str(e)})
            return

        m_gstep = re.match(r"^/api/goals/([^/]+)/steps$", path)
        if m_gstep:
            try:
                st = v12_store.add_goal_step(load_config(), m_gstep.group(1), str(body.get("text") or ""))
                if not st:
                    self._send_json(404, {"ok": False, "error": "Goal not found"})
                    return
                self._send_json(200, {"ok": True, "step": st, "goals": v12_store.list_goals(load_config(), board="all")})
            except Exception as e:
                self._send_json(400, {"ok": False, "error": str(e)})
            return

        if path == "/api/learning":
            try:
                cfg = load_config()
                att = None
                if body.get("data_url"):
                    att = v12_store.save_media_data_url(cfg, str(body["data_url"]), label="Reflection")
                entry = v12_store.record_learning_opportunity(
                    cfg,
                    str(body.get("task") or ""),
                    str(body.get("takeaway") or ""),
                    board=board,
                    goal_title=str(body.get("goal_title") or ""),
                    author=str(body.get("author") or ""),
                    attachment=att,
                )
                if body.get("archive_note_id"):
                    delete_note_item(str(body["archive_note_id"]), board=board)
                if body.get("goal_id") and body.get("step_id"):
                    v12_store.update_goal_step(cfg, str(body["goal_id"]), str(body["step_id"]), status="learning", reflection=entry["takeaway"], attachment=att)
                self._send_json(200, {
                    "ok": True,
                    "entry": entry,
                    "learning": v12_store.list_learning_opportunities(cfg),
                    "state": read_notes_state(board),
                    "goals": v12_store.list_goals(cfg, board="all"),
                })
            except Exception as e:
                self._send_json(400, {"ok": False, "error": str(e)})
            return

        if path == "/api/board/pull":
            txt = str(body.get("text") or body.get("title") or "").strip()
            author = str(body.get("author") or "Board").strip()
            if not txt:
                self._send_json(400, {"ok": False, "error": "Missing board text"})
                return
            item = add_note_item("From Gemmie & AI", txt, author=author, board=board)
            self._send_json(200, {"ok": True, "item": item, "state": read_notes_state(board)})
            return

        if path == "/api/sync":
            ops = body.get("ops") or []
            applied = 0
            for op in ops:
                kind = op.get("op")
                ob = str(op.get("board") or board)
                if kind == "add" and op.get("text"):
                    add_note_item(str(op.get("section") or "Morning / Today"), str(op["text"]), author=str(op.get("author") or ""), done=bool(op.get("done", False)), board=ob)
                    applied += 1
                elif kind == "toggle" and op.get("id"):
                    patch_note_item(str(op["id"]), {"done": bool(op.get("done", True))}, board=ob)
                    applied += 1
                elif kind == "delete" and op.get("id"):
                    delete_note_item(str(op["id"]), board=ob)
                    applied += 1
            self._send_json(200, {
                "ok": True,
                "applied": applied,
                "notes": read_notes_state(board),
                "accomplished": read_accomplished_state(),
                "reminders": load_reminders(),
            })
            return

        if path == "/api/notes/clear-done":
            n = clear_done_items(board=board)
            self._send_json(200, {"ok": True, "archived": n, "state": read_notes_state(board), "accomplished": read_accomplished_state()})
            return

        if path == "/api/notes/mark-read":
            unread_ai_count = 0
            notify_tray_badge()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/notes/open-file":
            p = get_notes_path(board)
            subprocess.Popen(["xdg-open", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._send_json(200, {"ok": True, "path": str(p)})
            return

        if path == "/api/notes/encryption":
            enable = bool(body.get("encrypt"))
            res = toggle_board_encryption(board, enable)
            self._send_json(200, res)
            return

        if path == "/api/reminders":
            title = str(body.get("title") or "").strip()
            if not title:
                self._send_json(400, {"ok": False, "error": "Reminder title required"})
                return
            rems = load_reminders()
            new_rem = {
                "id": f"rem-{hashlib.sha1(f'{time.time()}{title}'.encode()).hexdigest()[:8]}",
                "title": title[:80],
                "message": str(body.get("message") or title).strip()[:240],
                "mode": "daily" if body.get("mode") == "daily" else "interval",
                "every_min": max(1, int(body.get("every_min") or 45)),
                "daily_time": str(body.get("daily_time") or "09:00").strip()[:5],
                "enabled": bool(body.get("enabled", True)),
                "notify_phone": bool(body.get("notify_phone", False)),
                "last_fired": time.time(),
                "last_fired_date": "",
            }
            rems.append(new_rem)
            save_reminders(rems)
            self._send_json(200, {"ok": True, "reminder": new_rem, "reminders": rems})
            return

        m_rtest = re.match(r"^/api/reminders/([^/]+)/test$", path)
        if m_rtest:
            rid = m_rtest.group(1)
            rems = load_reminders()
            rem = next((r for r in rems if r["id"] == rid), None)
            if not rem:
                self._send_json(404, {"ok": False, "error": "Reminder not found"})
                return
            res = trigger_reminder(rem, force=True)
            self._send_json(200, res)
            return

        if path == "/api/phone/push":
            title = str(body.get("title") or "EkkoRoot Morning Notes").strip()
            msg = str(body.get("message") or body.get("text") or "").strip()
            if not msg:
                self._send_json(400, {"ok": False, "error": "Empty push message"})
                return
            res = send_phone_push(title, msg)
            self._send_json(200 if res.get("ok") else 502, res)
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

        m_rest = re.match(r"^/api/accomplished/([a-f0-9]+)/restore$", path)
        if m_rest:
            restored = delete_accomplished_item(m_rest.group(1), restore_to_notes=True)
            if not restored:
                self._send_json(404, {"ok": False, "error": "Accomplished item not found"})
                return
            self._send_json(200, {"ok": True, "restored": restored, "notes": read_notes_state(), "accomplished": read_accomplished_state()})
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

        board = str(body.get("board") or (urllib.parse.parse_qs(parsed.query).get("board") or ["user1"])[0])
        m_note = re.match(r"^/api/notes/([a-f0-9]+)$", path)
        if m_note:
            updated = patch_note_item(m_note.group(1), body, board=board)
            if not updated:
                self._send_json(404, {"ok": False, "error": "Note not found"})
                return
            self._send_json(200, {"ok": True, "item": updated, "state": read_notes_state(board)})
            return

        m_gstep = re.match(r"^/api/goals/([^/]+)/steps/([^/]+)$", path)
        if m_gstep:
            cfg = load_config()
            att = None
            if body.get("data_url"):
                att = v12_store.save_media_data_url(cfg, str(body["data_url"]), label="Goal step")
            goal, step = v12_store.update_goal_step(
                cfg, m_gstep.group(1), m_gstep.group(2),
                status=body.get("status"),
                reflection=body.get("reflection"),
                add_progress=body.get("add_progress"),
                attachment=att,
            )
            if not step:
                self._send_json(404, {"ok": False, "error": "Goal step not found"})
                return
            if body.get("status") == "done" and goal:
                record_accomplished(f"[{goal['title']}] {step['text']}")
            self._send_json(200, {"ok": True, "step": step, "goals": v12_store.list_goals(cfg, board="all"), "accomplished": read_accomplished_state()})
            return

        m_rem = re.match(r"^/api/reminders/([^/]+)$", path)
        if m_rem:
            rid = m_rem.group(1)
            rems = load_reminders()
            target = next((r for r in rems if r["id"] == rid), None)
            if not target:
                self._send_json(404, {"ok": False, "error": "Reminder not found"})
                return
            for k in ("title", "message", "mode", "daily_time"):
                if k in body:
                    target[k] = str(body[k]).strip()
            if "every_min" in body:
                target["every_min"] = max(1, int(body["every_min"]))
            if "enabled" in body:
                target["enabled"] = bool(body["enabled"])
                if target["enabled"]:
                    target["last_fired"] = time.time()
            if "notify_phone" in body:
                target["notify_phone"] = bool(body["notify_phone"])
            save_reminders(rems)
            self._send_json(200, {"ok": True, "reminder": target, "reminders": rems})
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
                self._send_json(200, {"ok": True, "config": cfg, "network_urls": get_network_urls(int(cfg.get("listen_port") or 8765))})
            except Exception as e:
                self._send_json(400, {"ok": False, "error": str(e)})
            return
        self._send_json(404, {"ok": False, "error": "Not found"})

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if not self._check_auth():
            return
        qs = urllib.parse.parse_qs(parsed.query)
        board = (qs.get("board") or ["user1"])[0]
        m_note = re.match(r"^/api/notes/([a-f0-9]+)$", parsed.path)
        if m_note:
            ok = delete_note_item(m_note.group(1), board=board)
            self._send_json(200 if ok else 404, {"ok": ok, "state": read_notes_state(board)})
            return
        m_gstep_del = re.match(r"^/api/goals/([^/]+)/steps/([^/]+)$", parsed.path)
        if m_gstep_del:
            ok = v12_store.delete_goal_step(load_config(), m_gstep_del.group(1), m_gstep_del.group(2))
            self._send_json(200 if ok else 404, {"ok": ok, "goals": v12_store.list_goals(load_config(), board="all")})
            return
        m_goal_del = re.match(r"^/api/goals/([^/]+)$", parsed.path)
        if m_goal_del:
            ok = v12_store.delete_goal(load_config(), m_goal_del.group(1))
            self._send_json(200 if ok else 404, {"ok": ok, "goals": v12_store.list_goals(load_config(), board="all")})
            return
        m_lrn_del = re.match(r"^/api/learning/([^/]+)$", parsed.path)
        if m_lrn_del:
            ok = v12_store.delete_learning_opportunity(load_config(), m_lrn_del.group(1))
            self._send_json(200 if ok else 404, {"ok": ok, "learning": v12_store.list_learning_opportunities(load_config())})
            return
        m_acc = re.match(r"^/api/accomplished/([a-f0-9]+)$", parsed.path)
        if m_acc:
            ok = bool(delete_accomplished_item(m_acc.group(1), restore_to_notes=False))
            self._send_json(200 if ok else 404, {"ok": ok, "accomplished": read_accomplished_state()})
            return
        m_rem = re.match(r"^/api/reminders/([^/]+)$", parsed.path)
        if m_rem:
            rid = m_rem.group(1)
            rems = load_reminders()
            kept = [r for r in rems if r["id"] != rid]
            if len(kept) == len(rems):
                self._send_json(404, {"ok": False, "error": "Reminder not found"})
                return
            save_reminders(kept)
            self._send_json(200, {"ok": True, "reminders": kept})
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

    # Local UI connects via 127.0.0.1 even if server listens on 0.0.0.0 for LAN/Android PWA sync!
    ui_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    url = f"http://{ui_host}:{port}/"
    icon_path = str(ASSETS_DIR / "ekkoroot-icon-64.png")

    # High-contrast Breeze-proof dark CSS (background-image: none stops KDE Breeze from blanking buttons!)
    css = Gtk.CssProvider()
    css.load_from_data(b"""
        window.ekko-popup {
            background-color: #0d1528;
            background-image: none;
            color: #eef4ff;
            border: 1px solid #38f2d8;
        }
        window.ekko-popup entry {
            background-color: #080e1c;
            background-image: none;
            color: #eef4ff;
            caret-color: #38f2d8;
            border: 1px solid #334155;
            border-radius: 6px;
            padding: 6px 8px;
        }
        window.ekko-popup combobox button {
            background-color: #15213d;
            background-image: none;
            color: #eef4ff;
            border: 1px solid #334155;
            border-radius: 6px;
            padding: 4px 8px;
        }
        window.ekko-popup button.ekko-save {
            background-color: #f5c26b;
            background-image: none;
            box-shadow: none;
            color: #0b1020;
            font-weight: bold;
            border: none;
            border-radius: 6px;
            padding: 6px 14px;
        }
        window.ekko-popup button.ekko-menu-btn {
            background-color: #16223d;
            background-image: none;
            box-shadow: none;
            color: #eef4ff;
            border: 1px solid #27385c;
            border-radius: 7px;
            padding: 7px 12px;
        }
        window.ekko-popup button.ekko-menu-btn:hover {
            background-color: #1f3157;
            border-color: #38f2d8;
            color: #38f2d8;
        }
    """)
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_USER)

    # 1. Main Full Collapsible Notes Drawer Window
    win = Gtk.Window(title="EkkoRoot Morning Notes v1.2")
    win.set_default_size(500, 720)
    win.set_size_request(360, 440)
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
    quick_win.set_default_size(420, 134)
    quick_win.set_skip_taskbar_hint(True)
    quick_win.set_keep_above(True)
    quick_win.set_icon_from_file(icon_path)

    qbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    qbox.set_border_width(12)

    qhead = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    qlbl = Gtk.Label()
    qlbl.set_markup('<span foreground="#f5c26b" weight="bold">⚡ Quick Note (Enter to Save · Esc to Close)</span>')
    qlbl.set_xalign(0.0)
    qopen_full = Gtk.Button()
    qopen_lbl = Gtk.Label()
    qopen_lbl.set_markup('<span foreground="#38f2d8" weight="bold">Full ↗</span>')
    qopen_full.add(qopen_lbl)
    qopen_full.get_style_context().add_class("ekko-menu-btn")
    qopen_full.connect("clicked", lambda *_: (quick_win.hide(), toggle_full_window(force_show=True)))
    qhead.pack_start(qlbl, True, True, 0)
    qhead.pack_end(qopen_full, False, False, 0)
    qbox.pack_start(qhead, False, False, 0)

    qentry = Gtk.Entry()
    qentry.set_placeholder_text("Type a quick thought or click 🎙️ to dictate...")
    qbox.pack_start(qentry, False, False, 0)

    qfoot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    qsec = Gtk.ComboBoxText()
    qboard = Gtk.CheckButton()
    qboard_lbl = Gtk.Label()
    qboard_lbl.set_markup('<span foreground="#cbd5e1">Board</span>')
    qboard.add(qboard_lbl)
    qmic = Gtk.Button()
    qmic_lbl = Gtk.Label()
    qmic_lbl.set_markup('<span foreground="#38f2d8" weight="bold">🎙️</span>')
    qmic.add(qmic_lbl)
    qmic.set_tooltip_text("Click to record voice dictation (click again to transcribe)")
    qmic.get_style_context().add_class("ekko-menu-btn")
    qsave = Gtk.Button()
    qsave_lbl = Gtk.Label()
    qsave_lbl.set_markup('<span foreground="#0b1020" weight="bold">Save</span>')
    qsave.add(qsave_lbl)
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
                qlbl.set_markup(f'<span foreground="#ef4444" weight="bold">⚠️ {GLib.markup_escape_text(res.get("error", "Mic unavailable")[:48])}</span>')
                return
            qvoice_on["active"] = True
            qmic_lbl.set_markup('<span foreground="#ef4444" weight="bold">⏹️ Stop</span>')
            qlbl.set_markup('<span foreground="#38f2d8" weight="bold">🎙️ Listening... click ⏹️ when done</span>')
        else:
            qvoice_on["active"] = False
            qmic_lbl.set_markup('<span foreground="#f5c26b" weight="bold">⏳</span>')
            qlbl.set_markup('<span foreground="#f5c26b" weight="bold">⏳ Transcribing locally on CPU...</span>')

            def _worker() -> None:
                res = stop_voice_and_transcribe()

                def _apply() -> bool:
                    qmic_lbl.set_markup('<span foreground="#38f2d8" weight="bold">🎙️</span>')
                    qlbl.set_markup('<span foreground="#f5c26b" weight="bold">⚡ Quick Note (Enter to Save · Esc to Close)</span>')
                    if res.get("ok") and res.get("text"):
                        cur = qentry.get_text().strip()
                        qentry.set_text((cur + " " + res["text"]).strip())
                        qentry.grab_focus()
                        qentry.set_position(-1)
                    elif not res.get("ok"):
                        qlbl.set_markup(f'<span foreground="#ef4444" weight="bold">⚠️ {GLib.markup_escape_text(res.get("error", "Dictation failed")[:48])}</span>')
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
        qboard.set_active(False)
        qentry.set_text("")
        quick_win.show_all()
        if not cfg.get("board_sync_enabled"):
            qboard.hide()
        position_near_bottom_right(quick_win)
        quick_win.present()
        qentry.grab_focus()

    # 3. Breeze-Proof, Wayland-Safe Right-Click Context Menu Window (Fixed blank-box bug!)
    menu_win = Gtk.Window(title="EkkoRoot Menu")
    menu_win.get_style_context().add_class("ekko-popup")
    menu_win.set_icon_from_file(icon_path)
    menu_win.set_decorated(False)
    menu_win.set_resizable(False)
    menu_win.set_default_size(255, 290)
    menu_win.set_skip_taskbar_hint(True)
    menu_win.set_keep_above(True)

    mbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
    mbox.set_border_width(10)

    mhead = Gtk.Label()
    mhead.set_markup('<span foreground="#f5c26b" weight="bold">EkkoRoot Morning Notes</span>')
    mhead.set_xalign(0.0)
    mbox.pack_start(mhead, False, False, 2)

    def hide_menu_popup() -> None:
        if menu_win.get_visible():
            menu_win.hide()

    def add_menu_item(label: str, cb: Any, color: str = "#eef4ff") -> None:
        b = Gtk.Button()
        lbl = Gtk.Label()
        lbl.set_markup(f'<span foreground="{color}" weight="semibold">{GLib.markup_escape_text(label)}</span>')
        lbl.set_xalign(0.0)
        b.add(lbl)
        b.get_style_context().add_class("ekko-menu-btn")
        b.connect("clicked", lambda *_: (hide_menu_popup(), cb()))
        mbox.pack_start(b, False, False, 0)

    add_menu_item("⚡ Quick-Entry Note", toggle_quick_entry, "#f5c26b")
    add_menu_item("🎙️ Quick Voice Note", lambda: run_tray_action("voice_note"), "#38f2d8")
    add_menu_item("☀️ Show / Hide Morning Notes", lambda: toggle_full_window())
    add_menu_item("✨ Ask AI Morning Brief", trigger_ai_brief, "#c084fc")
    add_menu_item("📝 Open Raw Morning-Notes.md", open_raw_md)
    add_menu_item("🌐 Open in Browser", lambda: subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    add_menu_item("✕ Quit Tray Notes", Gtk.main_quit, "#f87171")
    menu_win.add(mbox)
    menu_win.connect("delete-event", lambda *_: (menu_win.hide(), True)[1])
    menu_win.connect("key-press-event", lambda _w, ev: (menu_win.hide(), True)[1] if ev.keyval == Gdk.KEY_Escape else False)

    def show_context_menu(x: int = 0, y: int = 0) -> None:
        if menu_win.get_visible():
            menu_win.hide()
            return
        menu_win.show_all()
        menu_win.queue_draw()
        position_near_bottom_right(menu_win)
        menu_win.present()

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

    click_timer_id = {"id": None}

    def on_tray_left_click() -> None:
        cfg = load_config()
        delay_ms = int(cfg.get("tray_double_click_ms") or 280)
        if click_timer_id["id"] is not None:
            GLib.source_remove(click_timer_id["id"])
            click_timer_id["id"] = None
            run_tray_action(cfg.get("tray_double_click") or "toggle_full")
            return

        def fire_single() -> bool:
            click_timer_id["id"] = None
            run_tray_action(load_config().get("tray_left_click") or "quick_entry")
            return False

        click_timer_id["id"] = GLib.timeout_add(delay_ms, fire_single)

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
            print("[EkkoRoot Tray Notes v1.1] Native KDE StatusNotifierItem active (1-click, 2-click & right-click ready!)")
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
    parser = argparse.ArgumentParser(description="EkkoRoot Tray Notes v1.1 — Collapsible Taskbar Notes, Timers, Android PWA & AI Listener")
    parser.add_argument("--headless", action="store_true", help="Run HTTP AI/Notes API without GTK tray window")
    parser.add_argument("--foreground", action="store_true", help="Stay attached to terminal instead of detaching")
    parser.add_argument("--open", action="store_true", help="Open the notes drawer immediately on launch")
    parser.add_argument("--port", type=int, default=0, help="Override HTTP listen port")
    args = parser.parse_args()

    cfg = load_config()
    get_notes_path()
    get_accomplished_path()
    load_reminders()

    host = cfg.get("listen_host") or "127.0.0.1"
    port = args.port or int(cfg.get("listen_port") or 8765)

    srv = start_http_server(host, port)
    threading.Thread(target=reminder_scheduler_loop, daemon=True).start()
    print(f"[EkkoRoot Tray Notes v1.2] Listening on http://{host}:{port} -> {get_notes_path()}")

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
