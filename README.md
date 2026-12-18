# FLUX Desktop Command HUD

FLUX is a Windows desktop AI assistant inspired by Skydive. Its Electron/React HUD connects to a Python runtime for multilingual chat (English, Hindi, Hinglish), voice, real-time Gemini Live audio/video interaction, and autonomous mouse/keyboard PC control. Gemini and NVIDIA NIM vision providers operate desktop and web apps with automatic failover; Groq provides fast chat and optional cloud voice transcription. FLUX is an independent open-source project, not the OpenAI Skydive product.

## Features

- **Real-Time Live Mode (`gemini-3.8-live`)**: Bidirectional voice + live desktop video stream with non-blocking OS tool calling, barge-in interruption, and Skydive-style visual spotlight guidance (`highlight_screen`).
- **High-Accuracy Grounded PC Control**:
  - **Set-of-Mark (SoM) Visual Grounding**: Annotates interactive controls with numbered `[1]`, `[2]`, `[3]` badges and sends a structured element table so the vision model acts via `click_id` / `type_into_id` with pre-click hit-test verification.
  - **Multi-Layer Perception**: Deep two-lane Windows UI Automation (prioritizing browser/Electron page content and scanning behind floating popups), zero-install **Windows Built-in WinRT OCR** fallback, `zoom_region` 4× high-resolution inspection, and an optional **Chrome/Edge CDP Bridge** (`FLUX_CDP_PORT=9222`) for direct DOM + URL grounding.
  - **App Knowledge Playbooks & Episodic Memory**: Curated semantic navigation guides (Instagram, YouTube, WhatsApp, Gmail, Spotify, VS Code, Notepad, Windows Settings, File Explorer, GitHub, browsers) plus local SQLite workflow memory (`~/.flux/episodic_memory.sqlite3`) that scrubs sensitive patterns and improves repeat tasks over time.
- **Safety Guardrails & Diagnostics**: Emergency Stop, Pause/Resume, Mouse Takeover Guard (`FLUX_MOUSE_TAKEOVER_GUARD`), password-field typing block, sensitive-action confirmation (`FLUX_CONFIRM_SENSITIVE`), click-through overlay filtering, and a Live Activity Monitor with PDF diagnostic export.

## Setup

Install Python 3.10+ and Node.js 22.12+ (or Node.js 24 LTS) on Windows, then from PowerShell:

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` with your provider keys and models, or configure them through **API Keys** in the HUD:
- Set `GEMINI_API_KEY` or `NVIDIA_API_KEY` for vision-based PC control (both together enable automatic failover).
- **Live Mode** requires `GEMINI_API_KEY` and a configured Live-compatible model (`GEMINI_LIVE_MODEL`).
- `GROQ_API_KEY` enables fast Groq chat and cloud voice transcription (`whisper-large-v3`); without it, voice falls back to local `faster-whisper`.

Environment variables take precedence over `.env`. Keep API keys private and never commit `.env`.

Start FLUX with:

```powershell
python main.py
```

The launcher installs missing npm dependencies and builds the Electron UI automatically when needed (`python app.py` runs the same launcher). Rebuild/restart after changing Electron or React source files.

## Using FLUX

- Expand the HUD to type a request, click **Listen (6s)** for voice input, or click **Live** for continuous real-time audio/video control.
- The optional background wake-word listener is disabled by default; set `WAKE_WORD_ENABLED=true` to enable it.
- Spoken audio and screen captures sent to cloud providers leave your computer.
- **Optional Browser DOM Grounding (Chrome/Edge CDP)**: Launch Chrome or Edge with `--remote-debugging-port=9222` (or set `FLUX_CDP_PORT`) to enable direct DOM element + URL grounding on web apps. When disabled, FLUX automatically falls back to Deep Windows UIA + WinRT OCR.

## Desktop Control Notes

- `click_id`, `type_into_id`, and `click_element` verify target visibility and foreground window state before clicking, and block typing into password fields.
- Pointer actions ignore click-through transparent overlays (such as Screen Aura), allow same-process sibling clicks when browser popups appear, and block clicks targeting the FLUX HUD itself.
- `scroll` accepts exact or partial foreground window titles (e.g. `"YouTube"` for `"(5) Video - YouTube - Google Chrome"`) and rejects unrelated windows.
- FLUX operates on the primary display; observe actions and confirm important results. Sensitive-action confirmation is guided by agent instructions and should not be treated as a complete enforcement boundary.

## Optional Services

- **Weather**: Set `OPENWEATHER_API_KEY` and `DEFAULT_CITY`.
- **Telegram Remote Control**: Set `TELEGRAM_ENABLED=true`, `TELEGRAM_BOT_TOKEN`, and `TELEGRAM_ALLOWED_USER_IDS`. An empty allowlist is for initial `/id` pairing only; add your user ID before issuing remote tasks. Optional voice dependencies are in `requirements-telegram.txt`.

## Validation & Tests

Use the **Live Activity Monitor** in the HUD to inspect provider routing, grounding counts, pointer checks, and export Diagnostic PDF reports.

Run the full Python test suite and UI typecheck from the project root:

```powershell
python -m unittest discover -s tests -p "test_*.py"
cd flux-ui
npm.cmd run typecheck
```

Automated unit tests verify grounding, safety checks, hybrid routing, and live session behavior, but do not replace live testing in an actual Windows session.

## License

Copyright (C) 2026 [Sanu Sharma](https://github.com/sanusharma-ui) (`sanusharma-ui`)

This project is licensed under the **GNU General Public License v3.0 (GPL-3.0)** — see the [LICENSE](LICENSE) file for details.
