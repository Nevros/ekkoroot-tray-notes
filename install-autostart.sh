#!/usr/bin/env bash
# Installs a standard XDG desktop autostart entry (~/.config/autostart/ekkoroot-tray-notes.desktop)
# so EkkoRoot Tray Notes starts quietly on your taskbar every time you log in.
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AUTOSTART_DIR="${HOME}/.config/autostart"
mkdir -p "${AUTOSTART_DIR}"

cat > "${AUTOSTART_DIR}/ekkoroot-tray-notes.desktop" << EOF
[Desktop Entry]
Type=Application
Name=EkkoRoot Morning Notes
Comment=Collapsible taskbar notes drawer & universal AI listener
Exec=${DIR}/start.sh
Icon=${DIR}/assets/ekkoroot-icon-64.png
Terminal=false
Categories=Utility;
X-GNOME-Autostart-enabled=true
EOF

echo "Installed autostart entry -> ${AUTOSTART_DIR}/ekkoroot-tray-notes.desktop"
