# FLUX

### Windows AI Command HUD

[![Platform](https://img.shields.io/badge/platform-Windows-0078D4?style=for-the-badge&logo=windows&logoColor=white)](https://www.microsoft.com/windows)
[![Python](https://img.shields.io/badge/Python-3.10+-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![Electron](https://img.shields.io/badge/Electron-35-47848F?style=for-the-badge&logo=electron&logoColor=white)](https://www.electronjs.org/)
[![React](https://img.shields.io/badge/React-19-61DAFB?style=for-the-badge&logo=react&logoColor=111827)](https://react.dev/)
[![License](https://img.shields.io/badge/license-GPL--3.0-orange?style=for-the-badge)](LICENSE)

**FLUX** is a multilingual, screen-aware desktop assistant for Windows. It combines an Electron/React command HUD with a private local Python runtime for chat, voice, real-time vision, browser control, and grounded Windows desktop actions.

> FLUX is an independent open-source project. It is inspired by modern desktop assistants but is not the OpenAI Skydive product.

---

## Why FLUX?

- **See and act on the desktop** with Set-of-Mark grounding, Windows UI Automation, OCR, and optional browser CDP.
- **Talk naturally** in English, Hindi, or Hinglish through 6-second voice capture, wake-word mode, or Gemini Live.
- **Choose your providers** with Gemini, NVIDIA NIM, and Groq support plus vision-provider failover.
- **Stay in control** with mouse takeover protection, password-field blocking, sensitive-action checks, pause, and emergency stop.
- **Keep useful context** through app-specific playbooks and a local, scrubbed episodic workflow memory.

---

## Features

| Area | Capabilities |
|---|---|
| **Command HUD** | Edge-docked orb, expanded chat panel, starter prompts, live status, settings, themes, sound cues, voice replies |
| **Live Mode** | Bidirectional Gemini audio/video, live screen frames, interruption/barge-in, tool calling, and visual screen guidance |
| **Desktop perception** | Deep Windows UIA scans, WinRT OCR fallback, 4x region zoom, Set-of-Mark element badges, and hit-test verification |
| **Browser control** | Chrome/Edge CDP discovery, universal read-only page maps, browser actions, URL and DOM grounding |
| **Voice** | Groq cloud transcription or isolated local Faster Whisper, VAD auto-stop, wake-word listener, and Telegram voice notes |
| **AI providers** | Gemini vision/chat/live, NVIDIA NIM vision/chat, and Groq fast chat/transcription |
| **Automation knowledge** | App playbooks for YouTube, Gmail, WhatsApp, Instagram, Spotify, VS Code, Settings, and more |
| **Memory** | Local SQLite episodic memory with sensitive-pattern scrubbing |
| **Remote access** | Optional Telegram bot control with user allowlisting |
| **Diagnostics** | Live Activity Monitor, structured trace events, and PDF diagnostic reports |

---

## Quick Start

### Requirements

- Windows 10 or 11
- Python **3.10+**
- Node.js **22.12+** or Node.js **24 LTS**
- A Gemini, NVIDIA NIM, or Groq API key for the provider you want to use

### 1. Install Python dependencies

```powershell
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### 2. Create local configuration

```powershell
Copy-Item .env.example .env
```

Open `.env` and add the provider keys you want to use. For a standard setup:

```dotenv
VISION_PROVIDER=auto
GEMINI_API_KEY=your_gemini_key
NVIDIA_API_KEY=your_nvidia_key
GROQ_API_KEY=your_groq_key
```

You can also configure providers through **API Keys & Providers** in the expanded FLUX HUD.

### 3. Launch

```powershell
python main.py
```

On first launch, the launcher installs the Electron dependencies and builds the React UI. `python app.py` is a compatibility launcher that runs the same start-up flow.

---

## How to Use FLUX

1. Start FLUX and expand the edge-docked orb.
2. Type a request or use a starter prompt.
3. Click **Listen (6s)** for a single voice command.
4. Enable **Live** for continuous microphone and desktop-video interaction.
5. Use **Pause**, **Stop**, or the mouse takeover guard whenever you want to interrupt or regain control.

Example requests:

```text
Open YouTube and search for the latest Mars mission.
What's on my screen right now?
Open Chrome and find the catalog search box.
How do I change the Windows display scale?
Set Windows apps theme to dark.
Check the weather in Nagpur.
```

FLUX distinguishes guidance from action. Asking “where is…” or “show me…” may produce an on-screen highlight without moving the mouse. Asking to perform a task enables desktop actions subject to safety rules.

---

## Provider Configuration

Environment variables are loaded from the root `.env`; process environment variables take precedence. Secrets are saved locally and should never be committed.

| Variable | Purpose | Default |
|---|---|---|
| `VISION_PROVIDER` | Vision priority: `auto`, `nvidia`, or `gemini` | `auto` |
| `NVIDIA_API_KEY` | NVIDIA NIM API key | Empty |
| `NVIDIA_MODEL` | NVIDIA vision/chat model | `nvidia/nemotron-3.5-super-vl-120b-a12b` |
| `GEMINI_API_KEY` | Gemini vision and Live API key | Empty |
| `GEMINI_MODEL` | Gemini regular vision model | `gemini-3.1-flash-lite` |
| `GEMINI_LIVE_MODEL` | Gemini Live model | `gemini-3.8-live` |
| `GROQ_API_KEY` | Groq chat and cloud transcription key | Empty |
| `GROQ_MODEL` | Groq chat model | `llama-3.3-70b-versatile` |
| `WHISPER_MODEL` | Local or cloud Whisper model | `whisper-large-v3` |
| `WHISPER_LANGUAGE` | Optional speech language hint | Auto-detect |
| `FLUX_MOUSE_TAKEOVER_GUARD` | Pause actions when the mouse leaves control | `true` |
| `FLUX_CONFIRM_SENSITIVE` | Enable sensitive-action confirmation guidance | `true` |
| `WAKE_WORD_ENABLED` | Start the continuous wake-word listener | `false` |
| `OPENWEATHER_API_KEY` | Optional weather provider key | Empty |
| `DEFAULT_CITY` | Default weather city | `Nagpur` |

### Live Mode

Live Mode requires `GEMINI_API_KEY` and a Live-compatible `GEMINI_LIVE_MODEL`. It streams microphone audio and desktop frames to Gemini while allowing non-blocking OS tool calls.

### Voice fallback

- With `GROQ_API_KEY`, voice capture uses Groq Whisper transcription.
- Without it, voice uses the isolated local Faster Whisper worker.
- Setting `WAKE_WORD_ENABLED=true` enables the optional background listener.

---

## Browser Grounding

FLUX supports Chromium-family browser grounding through Chrome DevTools Protocol.

### Read-only mode

Launch your browser with:

```powershell
chrome.exe --remote-debugging-port=9222
```

Or set `FLUX_CDP_PORT=9222` for an already running compatible browser. CDP provides direct DOM controls and page URL context; read-only mode remains available across origins.

Supported Chromium-family browsers include Chrome, Edge, Brave, Vivaldi, Opera, and Chromium. Firefox falls back to Windows UIA and OCR.

### Authorized form actions

Browser mutations are opt-in and can be locked to one browser process and origin:

```dotenv
FLUX_CDP_SESSION=authorized_browser_process
FLUX_CDP_ORIGIN=https://example.com
FLUX_CDP_ACTIONS=1
```

These values are host-level safety gates, not a guarantee that every webpage is safe to automate. Review the target page and requested action before proceeding.

---

## Telegram Remote Control

Telegram access is disabled by default.

```dotenv
TELEGRAM_ENABLED=true
TELEGRAM_BOT_TOKEN=your_bot_token
TELEGRAM_ALLOWED_USER_IDS=
TELEGRAM_VOICE_LANGUAGE=
TELEGRAM_WHISPER_MODEL=base
```

The initial empty allowlist is intended for `/id` pairing only. Add the returned numeric user ID before allowing remote tasks. Optional Telegram voice dependencies:

```powershell
python -m pip install -r requirements-telegram.txt
```

---

## Safety and Privacy

FLUX is designed for local desktop assistance, but it can control your real applications and input devices.

- FLUX blocks typing into password fields.
- HUD overlays and the FLUX window are excluded from pointer targets.
- Mouse takeover and foreground-window checks protect accidental pointer actions.
- Emergency Stop aborts active work; Pause suspends runtime actions.
- Sensitive-action behavior is confirmation-guided and should not be treated as a complete security boundary.
- Episodic memory scrubs sensitive patterns before local storage.
- Microphone audio and screen captures sent to Gemini, NVIDIA, or Groq leave the computer.
- Keep `.env`, API keys, Telegram tokens, and browser authorization values private.
- Confirm important account, payment, download, deletion, signing, and messaging actions before relying on autonomous completion.

---

## Development

### Project structure

```text
.
├── main.py                     # Electron launcher
├── app.py                      # Compatibility launcher
├── backend/
│   ├── runtime.py              # JSON-lines bridge and runtime
│   ├── ai/                     # Gemini, NVIDIA, Live, routing
│   ├── browser_engine/         # CDP and browser page maps
│   ├── knowledge/              # Playbooks and episodic memory
│   ├── os_control/             # Windows grounding, input, safety
│   ├── services/               # Chat, weather, Telegram, screenshots
│   ├── voiceEngine/            # STT, wake-word, semantic intent
│   └── windows_settings_engine/ # Windows Settings catalog and routing
├── flux-ui/
│   ├── src/                    # React renderer
│   ├── electron/               # Electron main process
│   └── public/                 # Static assets
├── tests/                      # Python automated and manual tests
└── docs/                       # Phase handoff documentation
```

### Rebuild the UI

The launcher rebuilds changed UI sources automatically. To rebuild manually:

```powershell
cd flux-ui
npm.cmd install
npm.cmd run build
npm.cmd run typecheck
```

### Run Python tests

```powershell
python -m pytest tests
```

To run the unittest-style discovery explicitly:

```powershell
python -m unittest discover -s tests -p "test_*.py"
```

The tests cover OS control, grounding, browser actions, safety, live sessions, voice, Telegram, memory, telemetry, recovery, and Windows Settings. Live Gemini, browser, and desktop interaction scripts require an interactive Windows session and valid provider credentials.

Manual scripts include:

```text
tests/manual_chrome_input.py
tests/manual_live_search.py
tests/manual_windows_click.py
```

---

## Diagnostics

Open **Live Activity** from the expanded HUD to inspect:

- Provider routing and failover
- Grounding and UI element counts
- Pointer and click safety checks
- Task and tool progress
- Structured runtime trace events
- Exportable diagnostic PDFs

For a cold start or provider failure, also inspect the terminal running `python main.py`; provider and IPC errors are written to the runtime logs.

---

## Troubleshooting

### Electron does not start

```powershell
py -3 --version
node --version
npm.cmd --version
```

Confirm Python and Node.js are available, then rerun `python main.py`.

### A provider reports missing credentials

- Create `.env` from `.env.example`.
- Paste keys into `.env` or **API Keys & Providers**.
- Restart FLUX after changing process-level environment variables.
- Confirm the chosen model is available to the configured provider.

### Browser actions are unavailable

- Launch Chrome or Edge with remote debugging enabled.
- Set `FLUX_CDP_PORT` if needed.
- Verify the browser tab is active and visible.
- Use read-only page grounding first if authorized form mutation is not required.

### Local voice recognition fails

- Install the base requirements.
- Allow microphone access in Windows.
- Try Groq transcription with `GROQ_API_KEY`.
- Leave `WHISPER_LANGUAGE` empty for auto-detection.

---

## License

Copyright (C) 2026 [Sanu Sharma](https://github.com/sanusharma-ui)

FLUX is licensed under the **GNU General Public License v3.0**. See [LICENSE](LICENSE) for the complete text.
