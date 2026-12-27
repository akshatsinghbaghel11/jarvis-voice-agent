# Jarvis — Voice-Controlled Windows Computer Agent

A Gemini-powered desktop assistant that listens for a **wake word** (always-listening local speech detection) with a **typed terminal fallback**, and performs tasks across Windows using direct tools, PowerShell, and screen vision + mouse/keyboard control.

## Features
- **Turbo Real-Time Voice (`live_agent.py`, default)** — Streams 16 kHz mic audio straight into **Gemini Live 1** (`v1beta` Live Interactions WebSocket) and plays 24 kHz native voice audio directly back with **instant barge-in** (no separate STT or TTS round-trips!).
- **Automatic Classic Fallback (GPU-accelerated)** — Automatically switches to local **`faster-whisper` on NVIDIA CUDA (`int8_float16`)** with CPU fallback + wake word (`"Hey Jarvis"`) + offline SAPI5 TTS if Live mode is disabled or hits daily free-tier limits.
- **Instant local fast-path** (`fast_path.py`) — Common typed commands (*time, date, mute, volume, media, open single apps/sites*) run in **~3 ms** with zero API calls.
- **Echo guard for laptop speakers** — Prevents speakers from self-interrupting Jarvis while still allowing loud barge-in (set `LIVE_ECHO_GUARD=false` in `.env` when using headphones).
- **Fast JPEG vision + normalized `0–1000` coordinates** — Screenshots encode as compressed JPEGs for faster upload, and GUI clicks map `0..1000` normalized coordinates accurately onto any display resolution.
- **Gemini model fallback** — Classic mode uses `gemini-3.8-flash` by default (compact 8-turn context) with fast failover to `gemini-3.5-flash` and `gemini-3.5-flash-lite` on temporary `503`/`429` errors.
- **Full computer control** (24 Gemini function-calling tools + multimodal vision):
  - Open apps (`chrome`, `vscode`, `notepad`, `spotify`, `settings`, etc.) & websites
  - Volume & media playback control, clipboard, system stats (CPU/RAM/battery/disk)
  - Search, read, write, copy, move, and delete files/folders
  - Run Windows PowerShell commands
  - Take screenshots, see your screen, click/move/scroll/drag the mouse, type text, press hotkeys, and switch windows
- **Built-in safety**
  - Asks **voice or terminal confirmation** before deleting files, killing processes, changing registry/firewall/network settings, shutting down, or installing/uninstalling software (`CONFIRM_RISKY_ACTIONS=true`).
  - **Emergency mouse abort:** slam your cursor to the **top-left corner** of your screen to immediately stop `pyautogui`.
  - Full audit log saved to `logs/agent.log` (git-ignored).

## Architecture
```text
TURBO LIVE (default):
  Mic (16 kHz PCM) ⇄ Gemini Live 1 (v1beta WS) + 24 Windows Tools ⇄ Speakers (24 kHz PCM)

CLASSIC FALLBACK (--classic):
  Mic (Wake Word) → faster-whisper (CUDA/CPU) → fast_path (~3ms) / Gemini → SAPI5 / edge-tts
```

## Setup (Windows)

1. **Install Python 3.10–3.12** from [python.org](https://www.python.org/downloads/windows/) (check **"Add Python to PATH"**) or run:
   ```powershell
   winget install Python.Python.3.12
   ```
2. Clone the repo and create a virtual environment:
   ```powershell
   git clone https://github.com/akshatsinghbaghel11/jarvis-voice-agent.git
   cd jarvis-voice-agent
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
3. Configure your API key:
   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```
   Paste your Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey) into `GEMINI_API_KEY`.
   > **Security note:** `.env` and `logs/` are excluded in `.gitignore`. Never commit your API key.
4. Verify your setup:
   ```powershell
   python main.py --check
   ```
5. *(Optional)* Tune microphone sensitivity for your room:
   ```powershell
   python main.py --calibrate
   ```
   Update `VAD_ENERGY_THRESHOLD` in `.env` with the suggested value.

## Running
- **Turbo real-time voice mode (default):**
  ```powershell
  python main.py
  ```
  (Or double-click `run.bat`. Use `--live` to force Live mode.)
- **Classic wake-word mode (GPU Whisper + local fast-path):** `python main.py --classic`
- **Text-only mode:** `python main.py --text`
- **Voice-only / background mode:** `python main.py --no-stdin`
- **Without spoken replies:** `python main.py --no-tts`

## Example Commands
- *"Hey Jarvis, open VS Code and Spotify."*
- *"Hey Jarvis, what's my battery and RAM usage?"*
- *"Hey Jarvis, find all PDF files in my Downloads folder."*
- *"Hey Jarvis, create a file called notes.txt on my Desktop with a quick shopping list."*
- *"Hey Jarvis, open Chrome and search YouTube for lofi beats."*
- *"Hey Jarvis, look at my screen and close the popup."*
- *"Hey Jarvis, turn the volume down."*

## Terminal Controls
While running, you can type:
- `reset` — clear conversation memory
- `mute` / `unmute` — toggle spoken replies
- `help` — show tips
- `quit` / `exit` — stop the agent

## Tips & Troubleshooting
- **First voice run:** `faster-whisper` downloads the `base.en` model once (~140 MB).
- **Want Hindi / multilingual voice input?** Set `STT_MODEL=base` and `STT_LANGUAGE=` (blank for auto-detect) in `.env`.
- **Want faster replies during peak API demand?** Set `GEMINI_MODEL=gemini-3.5-flash-lite` in `.env`.
- **Want exact 0–100% volume control?** Install optional packages: `pip install pycaw comtypes`.
- **Security tip:** Keep `CONFIRM_RISKY_ACTIONS=true` enabled while testing new automation. Consider running unrestricted tasks in a separate Windows user account or VM.
