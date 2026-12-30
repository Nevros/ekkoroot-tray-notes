# EkkoRoot Tray Notes
*Crafted by **EkkoRoot Works** — Unseen Roots Bridging Worlds, Servers & Community Tools*

![EkkoRoot Works](assets/ekkoroot-banner.png)

A tiny, **zero-pip-dependency** collapsible taskbar notes drawer for Linux (KDE Plasma, GNOME, XFCE) designed for humans AND any AI agent (local Ollama, Open WebUI, LM Studio, Claude, Gemini CLI, cron scripts, or remote OpenAI-compatible APIs) to share one clean morning checklist.

## Features (v1.3)
- **⭐ Yellow Focus Pin + All Lists Collapsible (New in v1.3!):** Tap **`⭐`** on any item to highlight it in glowing yellow (`⭐ FOCUS`) and automatically pin it to the top of its list! Every list across **Notes, Sanctuary Board, Goals, Accomplished Wins, Learning Reflections & Reminders** collapses cleanly with remembered state + **Expand All / Collapse All** controls.
- **👥 Couples & Multi-User Boards (`Me` · `Partner` · `🤝 Shared`):** Each person gets their own private plain-Markdown board (`Morning-Notes.md`, `Morning-Notes-Partner.md`) PLUS a shared household/couples board (`Morning-Notes-Shared.md`), with customizable board names right in `⚙️ Setup`.
- **🌅 Morning / ☀️ Noon / 🌙 Night Rhythm + 🎯 Linked Short→Long-Term Goals:** Organize daily tasks by time of day and link short-term milestones directly to Long-Term Goals with live completion progress bars.
- **🌱 Learning Opportunities (Healthy Growth Over "Failure"):** Reframe missed steps or tough experiments with a gentle `🌱` button that prompts *"What happened, and what could be done differently next time?"* — saved cleanly to `Morning-Notes-Learning.md` and displayed beside your wins in the **🏆 Growth** tab.
- **💬 Progress Notes & 📎 Screenshot / Memory Photo Attachments:** Expand any task to log timestamped progress updates and attach bug screenshots (with **`Ctrl+V` clipboard paste!**) or celebration memory photos on accomplishments (`Morning-Notes-Media/`).
- **Modifiable System Tray Interactions (Native KDE StatusNotifierItem):**
  - **Single Left-Click:** Pops open a snappy **Quick-Entry Note** bar (Enter to save & auto-close!).
  - **Double Left-Click:** Opens/collapses the full collapsible Morning Notes window.
  - **Right-Click:** Full tray context menu.
  - All tray click actions + double-click timing are customizable right inside `⚙️ Settings`!
- **🏆 Accomplished Log (`Morning-Notes-Accomplished.md`):** Every task you check off is automatically logged by date & time into a motivating **🏆 Done** tab (with Today's Wins counter & 1-click `↩ Restore`).
- **⏰ Recurring & Timed Tray Reminders:** Built-in **⏰ Timers** tab for interval popups (e.g. *Drink Water every 45 min*) or daily clock reminders (*Take Meds at 09:00*) with native desktop notifications (`notify-send`) and **Quiet Hours**.
- **📱 Installable Android PWA + Offline Auto-Sync + Phone Push:** Enable **Allow Home WiFi / Tailscale Sync** in `⚙️ Setup`, open your LAN/Tailscale URL on Android, and tap **Add to Home Screen**. Offline edits queue automatically and sync back to your PC as soon as you're on WiFi — plus 1-click **📲 Phone Push** via `ntfy` or any webhook!
- **100% Local Privacy-First Voice Dictation (`🎙️`):** Built right into both the 1-click Quick-Entry bar and full drawer using PipeWire (`pw-record`) + CPU-only `faster-whisper` (`0 MB` GPU VRAM!) — or point it at any OpenAI-compatible Whisper endpoint.
- **Plain Markdown First (`~/Documents/Morning-Notes.md`):** Editable in the taskbar popup, in Kate/Obsidian/VS Code, OR directly by any local AI CLI — auto-reloads live!
- **Universal Incoming AI Webhook (`http://127.0.0.1:8765`):** Any self-hosted AI, local agent, or automation script can read or push notes via simple JSON HTTP calls (with optional Bearer token protection).
- **Universal Outgoing AI Brief (`✨ Brief`):** Connect to **Local AI CLIs** (`agy -p`, `claude -p`, `gemini -p`), **Ollama** (`/api/chat`), OR **any OpenAI-compatible endpoint** (`/v1/chat/completions` — Open WebUI, Strata, LM Studio, vLLM, Groq, OpenRouter, etc.) to summarize and prioritize your morning list — with 1-click **`+ Save to Notes`**!
- **Optional Remote Board Sync:** Sync two-way with a self-hosted wallboard API (like Astral Sanctuary Command Board) so your desktop taskbar and wallboard share live status.

## Quick Start (Linux)
Requires system Python 3 + GTK3 / AyatanaAppIndicator3 / WebKit2GTK (pre-installed on most KDE/Arch/CachyOS/Ubuntu/Fedora desktops):

```bash
git clone https://github.com/Nevros/ekkoroot-tray-notes.git
cd ekkoroot-tray-notes
chmod +x start.sh install-autostart.sh
./start.sh --open
```

To start automatically every time you log in:
```bash
./install-autostart.sh
```

## Letting Any AI Add Morning Notes
Any AI tool, local LLM function call, or shell script can push a note straight to your taskbar:

```bash
curl -X POST http://127.0.0.1:8765/api/notes \
  -H "Content-Type: application/json" \
  -d '{"author":"Gemmie","section":"From Gemmie & AI","text":"Check BoothHop seller feedback!"}'
```

Read your current checklist as JSON or raw Markdown:
```bash
curl http://127.0.0.1:8765/api/notes
curl "http://127.0.0.1:8765/api/notes?format=markdown"
```
