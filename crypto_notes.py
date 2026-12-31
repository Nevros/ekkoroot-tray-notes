#!/usr/bin/env python3
"""
EkkoRoot Tray Notes — At-Rest AES-256-GCM Encryption for Personal .md Boards
Crafted by EkkoRoot Works (MIT License)

When enabled for a personal board (e.g. user1 or user2), the board's .md file on disk
is stored as authenticated AES-256-GCM ciphertext using a local app-only 256-bit key
(`APP_DIR/.notes_key`, mode 0600, gitignored). External text editors or file browsers
cannot read personal notes; ONLY EkkoRoot Tray Notes decrypts and displays them.
"""

from __future__ import annotations

import base64
import os
import secrets
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

APP_DIR = Path(__file__).resolve().parent
KEY_PATH = APP_DIR / ".notes_key"
MAGIC_PREFIX = "EKKO-AES256-GCM:"
FILE_BANNER = (
    "# EKKOROOT-ENCRYPTED-NOTES-V1\n"
    "# Personal notes are AES-256-GCM encrypted at rest.\n"
    "# Only EkkoRoot Tray Notes can decrypt and display this file.\n"
)


def _get_or_create_key() -> bytes:
    if KEY_PATH.is_file():
        raw = base64.b64decode(KEY_PATH.read_text(encoding="utf-8").strip())
        if len(raw) == 32:
            return raw
    key = secrets.token_bytes(32)
    KEY_PATH.write_text(base64.b64encode(key).decode("ascii") + "\n", encoding="utf-8")
    try:
        os.chmod(KEY_PATH, 0o600)
    except OSError:
        pass
    return key


def is_encrypted_text(raw: str) -> bool:
    for ln in (raw or "").splitlines():
        if ln.strip().startswith(MAGIC_PREFIX):
            return True
    return False


def encrypt_markdown(plaintext: str) -> str:
    key = _get_or_create_key()
    nonce = secrets.token_bytes(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), b"ekkoroot-tray-notes-v1")
    token = base64.b64encode(nonce + ct).decode("ascii")
    return f"{FILE_BANNER}{MAGIC_PREFIX}{token}\n"


def decrypt_markdown(raw: str) -> str:
    token = ""
    for ln in (raw or "").splitlines():
        s = ln.strip()
        if s.startswith(MAGIC_PREFIX):
            token = s[len(MAGIC_PREFIX):].strip()
            break
    if not token:
        return raw
    blob = base64.b64decode(token)
    if len(blob) < 28:
        raise ValueError("Corrupted encrypted notes payload")
    nonce, ct = blob[:12], blob[12:]
    key = _get_or_create_key()
    return AESGCM(key).decrypt(nonce, ct, b"ekkoroot-tray-notes-v1").decode("utf-8")


def is_board_encryption_enabled(cfg: dict[str, Any], board: str) -> bool:
    boards = cfg.get("encrypted_boards") or []
    return board in boards


def read_board_markdown(path: Path) -> tuple[str, bool]:
    """Return (plaintext_markdown, was_encrypted_on_disk)."""
    raw = path.read_text(encoding="utf-8")
    if is_encrypted_text(raw):
        return decrypt_markdown(raw), True
    return raw, False


def write_board_markdown(path: Path, plaintext: str, encrypt: bool) -> None:
    if encrypt:
        path.write_text(encrypt_markdown(plaintext), encoding="utf-8")
    else:
        path.write_text(plaintext, encoding="utf-8")
