#!/usr/bin/env python3
"""
EkkoRoot Tray Notes v1.2 — Multi-User Boards, Linked Short/Long-Term Goals,
Learning Opportunity Reflections, Progress Notes & Media Attachments Store.
Crafted by EkkoRoot Works (MIT License) — Zero third-party dependencies.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

store_lock = threading.RLock()

VALID_BOARDS = ("user1", "user2", "shared")
RHYTHM_SECTIONS = [
    "Morning / Today",
    "Noon",
    "Night",
    "From Gemmie & AI",
    "Ideas & Later",
]


def _now_date() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _now_hm() -> str:
    return datetime.now().strftime("%H:%M")


def _short_id(prefix: str, seed: str) -> str:
    return f"{prefix}-{hashlib.sha1(f'{time.time()}:{seed}'.encode('utf-8', 'ignore')).hexdigest()[:8]}"


def _base_notes_path(cfg: dict[str, Any]) -> Path:
    raw = cfg.get("notes_file") or str(Path.home() / "Documents" / "Morning-Notes.md")
    p = Path(os.path.expanduser(raw))
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def normalize_board(board: str | None) -> str:
    b = (board or "user1").strip().lower()
    return b if b in VALID_BOARDS else "user1"


def get_board_meta(cfg: dict[str, Any]) -> list[dict[str, str]]:
    u1 = (cfg.get("user1_name") or "Me").strip()[:24] or "Me"
    u2 = (cfg.get("user2_name") or "Partner").strip()[:24] or "Partner"
    boards = [{"id": "user1", "label": u1, "icon": "👤"}]
    if not cfg.get("hide_partner_board"):
        boards.append({"id": "user2", "label": u2, "icon": "💜"})
    boards.append({"id": "shared", "label": "Shared", "icon": "🤝"})
    return boards


def get_board_notes_path(cfg: dict[str, Any], board: str = "user1") -> Path:
    b = normalize_board(board)
    base = _base_notes_path(cfg)
    if b == "user1":
        p = base
        title = f"{cfg.get('user1_name') or 'Morning'} Notes & Shared AI Board"
    elif b == "user2":
        p = base.with_name(f"{base.stem}-Partner.md")
        u2 = (cfg.get("user2_name") or "Partner").strip() or "Partner"
        title = f"{u2}'s Personal Notes Board"
    else:
        p = base.with_name(f"{base.stem}-Shared.md")
        title = "Shared Couples & Household Board"

    if not p.exists():
        starter = (
            f"# {title}\n"
            "*Plain Markdown — editable by you, your partner, and any local or remote AI.*\n\n"
            "## Morning / Today\n"
            "- [ ] Start the morning gently & hydrate\n\n"
            "## Noon\n\n"
            "## Night\n\n"
            "## From Gemmie & AI\n\n"
            "## Ideas & Later\n"
        )
        p.write_text(starter, encoding="utf-8")
    return p


def get_media_dir(cfg: dict[str, Any]) -> Path:
    base = _base_notes_path(cfg)
    d = base.with_name(f"{base.stem}-Media")
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_meta_path(cfg: dict[str, Any]) -> Path:
    base = _base_notes_path(cfg)
    return base.with_name(f"{base.stem}-Meta.json")


def get_goals_path(cfg: dict[str, Any]) -> Path:
    base = _base_notes_path(cfg)
    return base.with_name(f"{base.stem}-Goals.json")


def get_learning_path(cfg: dict[str, Any]) -> Path:
    base = _base_notes_path(cfg)
    p = base.with_name(f"{base.stem}-Learning.md")
    if not p.exists():
        p.write_text(
            "# Learning Opportunities — Healthy Reflection & Growth\n"
            "*Not failures — experiments that taught us what to try differently next time.*\n\n",
            encoding="utf-8",
        )
    return p


# === MEDIA UPLOADS (SCREENSHOTS FOR BUGS & PHOTOS FOR MEMORIES/WINS) ===
ALLOWED_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}


def save_media_data_url(cfg: dict[str, Any], data_url: str, label: str = "") -> dict[str, Any]:
    if not data_url or not data_url.startswith("data:image/"):
        raise ValueError("Expected a base64 image data URL (data:image/...)")
    m = re.match(r"^data:(image/[a-zA-Z0-9.+-]+);base64,(.+)$", data_url.strip(), re.S)
    if not m:
        raise ValueError("Invalid base64 image payload")
    mime = m.group(1).lower()
    ext = ALLOWED_EXT.get(mime, ".png")
    raw = base64.b64decode(m.group(2))
    if len(raw) > 10 * 1024 * 1024:
        raise ValueError("Image exceeds 10 MB limit")

    h = hashlib.sha1(raw).hexdigest()[:10]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    fname = f"{stamp}_{h}{ext}"
    dest = get_media_dir(cfg) / fname
    dest.write_bytes(raw)
    return {
        "filename": fname,
        "url": f"/media/{fname}",
        "label": label.strip()[:80],
        "ts": int(time.time()),
        "size": len(raw),
    }


def resolve_media_file(cfg: dict[str, Any], filename: str) -> Path | None:
    clean = Path(filename).name
    if not clean or "/" in clean or "\\" in clean or clean.startswith("."):
        return None
    p = get_media_dir(cfg) / clean
    return p if p.is_file() else None


# === ITEM METADATA (PROGRESS NOTES, LINKED GOAL ID, PHOTO/SCREENSHOT ATTACHMENTS) ===
def _load_meta(cfg: dict[str, Any]) -> dict[str, Any]:
    p = get_meta_path(cfg)
    if not p.exists():
        return {"items": {}, "accomplished": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("items", {})
            data.setdefault("accomplished", {})
            return data
    except Exception:
        pass
    return {"items": {}, "accomplished": {}}


def _save_meta(cfg: dict[str, Any], data: dict[str, Any]) -> None:
    get_meta_path(cfg).write_text(json.dumps(data, indent=2), encoding="utf-8")


def item_meta_key(board: str, text: str) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip().lower())
    return hashlib.sha1(f"{normalize_board(board)}::{clean}".encode("utf-8", "ignore")).hexdigest()[:12]


def get_item_meta(cfg: dict[str, Any], board: str, text: str) -> dict[str, Any]:
    with store_lock:
        data = _load_meta(cfg)
        k = item_meta_key(board, text)
        entry = data["items"].get(k) or {}
        return {
            "meta_key": k,
            "goal_id": entry.get("goal_id") or "",
            "focused": bool(entry.get("focused", False)),
            "progress": list(entry.get("progress") or []),
            "attachments": list(entry.get("attachments") or []),
        }


def update_item_meta(
    cfg: dict[str, Any],
    board: str,
    text: str,
    *,
    goal_id: str | None = None,
    focused: bool | None = None,
    add_progress: str | None = None,
    progress_author: str = "",
    add_attachment: dict[str, Any] | None = None,
    remove_attachment: str | None = None,
) -> dict[str, Any]:
    with store_lock:
        data = _load_meta(cfg)
        k = item_meta_key(board, text)
        entry = data["items"].setdefault(k, {"goal_id": "", "focused": False, "progress": [], "attachments": []})
        if goal_id is not None:
            entry["goal_id"] = str(goal_id).strip()
        if focused is not None:
            entry["focused"] = bool(focused)
        if add_progress and add_progress.strip():
            entry.setdefault("progress", []).append({
                "id": _short_id("pr", add_progress),
                "date": _now_date(),
                "time": _now_hm(),
                "author": progress_author.strip()[:24],
                "text": add_progress.strip()[:400],
            })
        if add_attachment:
            entry.setdefault("attachments", []).append(add_attachment)
        if remove_attachment:
            entry["attachments"] = [a for a in entry.get("attachments", []) if a.get("filename") != remove_attachment]
        _save_meta(cfg, data)
        return {"meta_key": k, **entry}


def get_accomplished_meta(cfg: dict[str, Any], text: str) -> dict[str, Any]:
    with store_lock:
        data = _load_meta(cfg)
        k = hashlib.sha1(re.sub(r"\s+", " ", (text or "").strip().lower()).encode("utf-8", "ignore")).hexdigest()[:12]
        entry = data["accomplished"].get(k) or {}
        return {"acc_key": k, "attachments": list(entry.get("attachments") or []), "note": entry.get("note") or ""}


def attach_to_accomplished(cfg: dict[str, Any], text: str, attachment: dict[str, Any] | None = None, note: str | None = None) -> dict[str, Any]:
    with store_lock:
        data = _load_meta(cfg)
        k = hashlib.sha1(re.sub(r"\s+", " ", (text or "").strip().lower()).encode("utf-8", "ignore")).hexdigest()[:12]
        entry = data["accomplished"].setdefault(k, {"attachments": [], "note": ""})
        if attachment:
            entry.setdefault("attachments", []).append(attachment)
        if note is not None:
            entry["note"] = note.strip()[:300]
        _save_meta(cfg, data)
        return {"acc_key": k, **entry}


# === LINKED LONG-TERM & SHORT-TERM GOALS ===
def _load_goals_raw(cfg: dict[str, Any]) -> dict[str, Any]:
    p = get_goals_path(cfg)
    if not p.exists():
        starter = {
            "goals": [
                {
                    "id": "goal-home-health",
                    "board": "shared",
                    "title": "Build Our Healthy Life & Future Home",
                    "why": "Every small daily habit and indie project moves us closer together.",
                    "target_date": "",
                    "status": "active",
                    "created_at": _now_date(),
                    "steps": [],
                }
            ]
        }
        p.write_text(json.dumps(starter, indent=2), encoding="utf-8")
        return starter
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("goals"), list):
            return data
    except Exception:
        pass
    return {"goals": []}


def _save_goals_raw(cfg: dict[str, Any], data: dict[str, Any]) -> None:
    get_goals_path(cfg).write_text(json.dumps(data, indent=2), encoding="utf-8")


def list_goals(cfg: dict[str, Any], board: str = "all") -> list[dict[str, Any]]:
    with store_lock:
        goals = _load_goals_raw(cfg).get("goals", [])
        if board != "all":
            b = normalize_board(board)
            goals = [g for g in goals if g.get("board", "shared") == b or g.get("board") == "shared"]
        out = []
        for g in goals:
            steps = g.get("steps") or []
            total = len(steps)
            wins = sum(1 for s in steps if s.get("status") == "done")
            learnings = sum(1 for s in steps if s.get("status") == "learning")
            pct = int(round((wins / total) * 100)) if total else (100 if g.get("status") == "achieved" else 0)
            out.append({**g, "stats": {"total": total, "wins": wins, "learnings": learnings, "pct": pct}})
        return out


def create_goal(cfg: dict[str, Any], title: str, board: str = "shared", why: str = "", target_date: str = "") -> dict[str, Any]:
    clean = title.strip()[:120]
    if not clean:
        raise ValueError("Goal title required")
    with store_lock:
        data = _load_goals_raw(cfg)
        goal = {
            "id": _short_id("goal", clean),
            "board": normalize_board(board),
            "title": clean,
            "why": why.strip()[:240],
            "target_date": target_date.strip()[:20],
            "status": "active",
            "created_at": _now_date(),
            "steps": [],
        }
        data["goals"].insert(0, goal)
        _save_goals_raw(cfg, data)
        return goal


def add_goal_step(cfg: dict[str, Any], goal_id: str, text: str) -> dict[str, Any] | None:
    clean = text.strip()[:200]
    if not clean:
        raise ValueError("Short-term step text required")
    with store_lock:
        data = _load_goals_raw(cfg)
        goal = next((g for g in data["goals"] if g["id"] == goal_id), None)
        if not goal:
            return None
        step = {
            "id": _short_id("step", clean),
            "text": clean,
            "status": "open",  # open | done | learning
            "created_at": _now_date(),
            "reflection": "",
            "progress": [],
            "attachments": [],
        }
        goal.setdefault("steps", []).append(step)
        _save_goals_raw(cfg, data)
        return step


def update_goal_step(
    cfg: dict[str, Any],
    goal_id: str,
    step_id: str,
    *,
    status: str | None = None,
    reflection: str | None = None,
    add_progress: str | None = None,
    attachment: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    with store_lock:
        data = _load_goals_raw(cfg)
        goal = next((g for g in data["goals"] if g["id"] == goal_id), None)
        if not goal:
            return None, None
        step = next((s for s in goal.get("steps", []) if s["id"] == step_id), None)
        if not step:
            return goal, None
        if status in ("open", "done", "learning"):
            step["status"] = status
        if reflection is not None:
            step["reflection"] = reflection.strip()[:500]
        if add_progress and add_progress.strip():
            step.setdefault("progress", []).append({
                "date": _now_date(),
                "time": _now_hm(),
                "text": add_progress.strip()[:400],
            })
        if attachment:
            step.setdefault("attachments", []).append(attachment)
        _save_goals_raw(cfg, data)
        return goal, step


def delete_goal(cfg: dict[str, Any], goal_id: str) -> bool:
    with store_lock:
        data = _load_goals_raw(cfg)
        before = len(data["goals"])
        data["goals"] = [g for g in data["goals"] if g["id"] != goal_id]
        if len(data["goals"]) != before:
            _save_goals_raw(cfg, data)
            return True
        return False


def delete_goal_step(cfg: dict[str, Any], goal_id: str, step_id: str) -> bool:
    with store_lock:
        data = _load_goals_raw(cfg)
        goal = next((g for g in data["goals"] if g["id"] == goal_id), None)
        if not goal:
            return False
        before = len(goal.get("steps", []))
        goal["steps"] = [s for s in goal.get("steps", []) if s["id"] != step_id]
        if len(goal["steps"]) != before:
            _save_goals_raw(cfg, data)
            return True
        return False


# === LEARNING OPPORTUNITY REFLECTIONS (PLAIN MARKDOWN + JSON SIDECAR) ===
def record_learning_opportunity(
    cfg: dict[str, Any],
    task_text: str,
    what_different: str,
    *,
    board: str = "user1",
    goal_title: str = "",
    author: str = "",
    attachment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    clean_task = task_text.strip().replace("\n", " ")[:220]
    clean_diff = what_different.strip().replace("\n", " ")[:500]
    if not clean_task:
        raise ValueError("Task text required")
    if not clean_diff:
        clean_diff = "Noted as a learning moment — adjusting approach for next time."

    today = _now_date()
    tm = _now_hm()
    entry = {
        "id": _short_id("lrn", clean_task + clean_diff),
        "date": today,
        "time": tm,
        "board": normalize_board(board),
        "author": author.strip()[:24],
        "goal_title": goal_title.strip()[:80],
        "task": clean_task,
        "takeaway": clean_diff,
        "attachment": attachment,
    }

    with store_lock:
        p = get_learning_path(cfg)
        md = p.read_text(encoding="utf-8")
        hdr = f"## {today}"
        goal_tag = f" *(Goal: {entry['goal_title']})*" if entry["goal_title"] else ""
        img_tag = f" ![media]({attachment['url']})" if attachment else ""
        line = f"- 🌱 [{tm}] **{clean_task}**{goal_tag} — *Next time:* {clean_diff}{img_tag}"
        if hdr in md:
            md = md.replace(hdr + "\n", hdr + "\n" + line + "\n", 1)
        else:
            md = md.rstrip() + f"\n\n{hdr}\n{line}\n"
        p.write_text(md, encoding="utf-8")

        # Also store structured copy in Meta.json for clean UI rendering
        meta = _load_meta(cfg)
        meta.setdefault("learnings", []).insert(0, entry)
        meta["learnings"] = meta["learnings"][:200]
        _save_meta(cfg, meta)
    return entry


def list_learning_opportunities(cfg: dict[str, Any]) -> dict[str, Any]:
    with store_lock:
        meta = _load_meta(cfg)
        items = list(meta.get("learnings") or [])
        today = _now_date()
        return {
            "file": str(get_learning_path(cfg)),
            "today_count": sum(1 for x in items if x.get("date") == today),
            "total_count": len(items),
            "items": items,
        }


def delete_learning_opportunity(cfg: dict[str, Any], lid: str) -> bool:
    with store_lock:
        meta = _load_meta(cfg)
        before = len(meta.get("learnings") or [])
        meta["learnings"] = [x for x in meta.get("learnings") or [] if x.get("id") != lid]
        if len(meta["learnings"]) != before:
            _save_meta(cfg, meta)
            return True
        return False
