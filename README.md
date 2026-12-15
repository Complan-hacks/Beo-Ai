# Beo AI — Hybrid Cloud + Local-First Spatial AI Assistant

**Beo AI** is a Windows spatial desktop assistant combining a real-time **Three.js HUD** (`hud_server.py` + React/WebSockets), low-latency **voice control** (Groq Whisper / local `faster-whisper` + `en-GB-SoniaNeural` TTS), **multi-provider AI routing** (Groq, Google Gemini, OpenRouter, and local Ollama), **multimodal screen vision**, **Windows UI Automation**, a **God's Eye 3D airspace & orbital tracker**, and **Google Workspace + Playwright browser automation** behind a deterministic safety layer.

> **Note:** Mobile/Android phone bridge features are currently experimental (beta) and disabled/unsupported in this release.

---

## Key Capabilities

- **Spatial HUD & Voice Control** (`hud_server.py`, `frontend/`, `SpeechToText/`, `TextToSpeech/`):
  - Frameless HUD (`http://127.0.0.1:8000`) with a live Three.js plasma orb, floating Glance/Confirmation/Terminal/3D Workspace Cards, `Ctrl+K` command bar, and system tray launcher (`scripts/start_beo.py`).
  - Adaptive VAD voice capture with pre-roll buffering, AGC normalization, Groq `whisper-large-v3-turbo` / local `faster-whisper` transcription, wake-word (`"hey beo"`) + direct active-HUD listening, `"beo stop"` interruption, and `en-GB-SoniaNeural` voice output with adaptive per-app audio ducking.
- **Hybrid Multi-Provider AI Ladder** (`Brain/router.py`, `Brain/models.yaml`, `Brain/llm_client.py`):
  - Zero-LLM regex fast paths (`Brain/fast_path.py`) for instant OS/utility commands.
  - Cloud inference via **Groq** (`qwen/qwen3.8-27b`, `openai/gpt-oss-120b`), **Google Gemini** (`gemini-3.1-flash-lite-preview`, `gemini-3-flash-preview`), and **OpenRouter**, with **Ollama** (`qwen2.5:1.5b` / `qwen3:4b`) local fallback and automatic circuit breakers.
- **Google Workspace & Web Services** (`Brain/google_workspace_client.py`, `apps_script/buddha_bridge.gs`):
  - Read/search/summarize Gmail, run guided conversational email drafting, check/create Google Calendar events, list/search/create Google Drive files & Docs, append rows to Google Sheets, and launch Google/web services directly.
- **Media, YouTube & Windows OS Control** (`Tools/Simple_Automations/`, `Tools/desktop_uia.py`, `Laptop_Controls/`):
  - Stream songs/videos on YouTube (`yt-dlp` + `ffplay`), play Spotify tracks, control active media playback, snap/close windows, adjust volume/brightness, take screenshots, and mute/unmute call mics in Discord, Google Meet, WhatsApp, Zoom, or Teams.
- **Multimodal Screen Vision & Click-Through Overlay** (`Tools/screen_vision.py`, `UI/ui_highlight_overlay.py`, `Brain/vision_ar.py`):
  - Analyze what is currently on your screen or in an active video, draw non-blocking purple UI guidance boxes over target controls, and use Camera AR object tracking.
- **God's Eye 3D Spatial Intelligence** (`Tools/gods_eye/`):
  - Local 3D Earth HUD (`http://127.0.0.1:5055`) displaying live commercial airspace, nearest-aircraft telemetry, ISS orbital tracking, and Starlink constellation visualization.
- **Deep Research, Memory, Macros & DevOps** (`Brain/deep_research.py`, `Brain/memory_store.py`, `Brain/macros.py`, `integrations/`):
  - Two-tier cited deep research exported to Markdown, PDF, XLSX, or CSV; FTS5 conversation & clipboard recall; switchable personas; SQLite reminders & morning briefings; Playwright browser extraction; ConPTY embedded terminals; and Git/GitHub/Docker/SSH DevOps tools.
- **Deterministic Safety Core & Approval Outbox** (`Brain/policy.py`, `Brain/guards.py`, `Brain/outbox.py`):
  - `T0`–`T3` risk tiers, taint tracking, loop/cloud secret redaction guards, `DATA/_trash/` undo stack (last 50 file ops), SQLite audit log, and an interactive Approval Outbox where outgoing emails/messages/deletes can be approved, edited, or rejected from voice or HUD cards.

---

## Architecture Overview

```text
  Voice (HUD Mic / "hey beo") · HUD Chat (Ctrl+K) · CLI (typed_cli.py) · Telegram / n8n
                                        |
                                        v
                          hud_server.py  <-->  React Three.js Spatial HUD
                                        |
                                        v
                     Brain/fast_path.py  ->  Brain/intent_router.py
                                        |
              +-------------------------+-------------------------+
              v                         v                         v
      Safety & Outbox            ModelRouter Ladder         Tools & Agents
    (T0-T3, Guards, Undo)    (Groq / Gemini / Ollama)    (Vision, UIA, God's Eye,
                                                          Workspace, Browser, RAG)
```

---

## Quick Setup (Windows 10/11)

### 1. Clone the repository

```powershell
git clone https://github.com/Complan-hacks/Beo-Ai.git
cd Beo-Ai
```

### 2. Create a virtual environment and install dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install SpeechRecognition edge-tts pygame PyQt6 winotify python-telegram-bot flask playwright uiautomation mss pycaw comtypes mcp openai faster-whisper sounddevice fastapi uvicorn websockets pystray
playwright install chromium
```

### 3. Build the HUD frontend (if `frontend/dist` is not built yet)

```powershell
cd frontend
npm install
npm run build
cd ..
```

### 4. Configure `.env`

```powershell
Copy-Item .env.example .env
```

Set the keys you want to use in `.env`:
- **Recommended for fastest inference & voice**: `GROQ_API_KEY`, `GEMINI_API_KEY`, and `GOOGLE_API_KEY`
- **Voice lock**: `BEO_TTS_PROVIDER=edge` and `BEO_TTS_VOICE=en-GB-SoniaNeural`
- **Google Workspace (optional)**: Deploy [`apps_script/buddha_bridge.gs`](apps_script/buddha_bridge.gs) as a Google Apps Script Web App (`Execute as: Me`, `Who has access: Anyone`) and set `APPS_SCRIPT_URL`
- **Local fallback (optional)**: Install [Ollama](https://ollama.com), run `ollama serve`, and pull `ollama pull qwen2.5:1.5b` and `ollama pull qwen3:4b`

### 5. Launch Beo Spatial HUD

```powershell
.\start_beo.bat
```

Or test any command without a microphone via the typed CLI:

```powershell
.\.venv\Scripts\python.exe typed_cli.py --no-tts
```

> **Tip:** Wear headphones during voice demos so speaker audio does not feed back into your microphone.

---

## Commands Judges & Viewers Can Try

You can speak any of these sentences into the active HUD (or type them in the `Ctrl+K` command bar):

### Quick HUD, System & Telemetry Demo
- *"What time is it?"*
- *"What is today's date?"*
- *"Check my battery percentage."*
- *"Show me live telemetry."*
- *"How fast are you?"*
- *"Which model are you using?"*
- *"Take a screenshot."*
- *"Set a timer for 30 seconds."*
- *"What are the largest folders in my Desktop?"*
- *"Snap this window to the right."*

### YouTube, Music & Web Services
- *"Open YouTube."*
- *"Play blinding lights on YouTube."*
- *"Pause the music."*
- *"Play my favorite song."*
- *"Open Google Maps."*
- *"Open Google Translate."*
- *"Open Gemini and ask it to explain transformer attention."*

### Google Workspace (Gmail, Calendar, Drive, Docs, Sheets)
- *"Check my unread emails."*
- *"Summarize my inbox for today."*
- *"What is in my inbox?"*
- *"What is on my calendar today?"*
- *"Open Google Drive."*
- *"List my recent Google Drive files."*
- *"Send an email to Abhinav about the hackathon demo."* *(walks through guided drafting and queues in the Approval Outbox before sending)*

### Screen Vision & UI Guidance
- *"What is on my screen right now?"*
- *"What is this video about?"*
- *"Where do I click to export this?"*
- *"Mute me in Discord."* / *"Unmute me in Google Meet."*

### God's Eye 3D Spatial Globe
- *"Show me the airspace above India."*
- *"Find the closest airplane from my place."*
- *"Track the international space station."*
- *"Show me all the satellites of Starlink."*

### Deep Research, Files, Memory & Safety Outbox
- *"Research solid-state battery breakthroughs and export as PDF."*
- *"Open an embedded terminal."*
- *"What did we talk about yesterday?"*
- *"Switch to study buddy persona."*
- *"Brief me."*
- *"Remind me at 6 PM to review the demo."*
- *"Dry run delete file notes.txt."*
- *"Show the approval outbox."*
- *"What did you just do?"*

*(See [docs/FEATURES.md](docs/FEATURES.md) for the detailed command & stage reference.)*

---

## Verification Tests

Run the automated HUD, voice, router, and safety tests:

```powershell
.\.venv\Scripts\python.exe -m compileall -q .
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
```

---

## Privacy & Security

- **Secrets stay local**: `.env`, `credentials.json`, `token.json`, `service_account.json`, `.venv/`, local SQLite databases, and `DATA/voiceprint.npz` are excluded via `.gitignore`.
- **Approval Outbox & Risk Tiers**: Outgoing emails, messages, shell commands, and file deletions are gated by deterministic `T0`–`T3` safety policies and logged in `DATA/buddha_safety.db`.

---
