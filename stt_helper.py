#!/usr/bin/env python3
"""
Lightweight CPU-only local Whisper STT helper for EkkoRoot Tray Notes.
Runs via any Python environment with `faster-whisper` installed (0 MB GPU VRAM used!).
"""

from __future__ import annotations

import json
import sys


def main() -> int:
    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "error": "Usage: stt_helper.py <wav_path> [model_name]"}))
        return 1
    wav_path = sys.argv[1]
    model_name = sys.argv[2] if len(sys.argv) > 2 else "base.en"

    try:
        from faster_whisper import WhisperModel
    except Exception as e:
        print(json.dumps({"ok": False, "error": f"faster-whisper not installed in this Python env: {e}"}))
        return 1

    try:
        model = WhisperModel(model_name, device="cpu", compute_type="int8")
        segments, _info = model.transcribe(wav_path, beam_size=1, vad_filter=True)
        text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
        print(json.dumps({"ok": True, "text": text, "model": model_name}))
        return 0
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
