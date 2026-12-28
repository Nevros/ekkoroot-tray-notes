#!/usr/bin/env bash
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Pass --foreground or --headless to keep attached to terminal; otherwise detach cleanly!
for arg in "$@"; do
  if [[ "$arg" == "--foreground" || "$arg" == "--headless" ]]; then
    exec /usr/bin/python3 "${DIR}/tray_notes.py" "$@"
  fi
done

# Kill any previous EkkoRoot Tray Notes instance cleanly before relaunching
pkill -f "${DIR}/tray_notes.py" 2>/dev/null || true
sleep 0.2

nohup /usr/bin/python3 "${DIR}/tray_notes.py" "$@" >/tmp/ekkoroot-tray-notes.log 2>&1 </dev/null &
disown || true
echo "EkkoRoot Morning Notes started in system tray (log: /tmp/ekkoroot-tray-notes.log)"
