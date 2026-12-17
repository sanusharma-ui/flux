# FLUX Desktop Command HUD

FLUX is a Windows desktop assistant inspired by Skydive. Its Electron/React HUD connects to a Python runtime for chat, voice, screen observation and mouse/keyboard control. Gemini and NVIDIA vision providers can operate desktop apps; Groq provides chat and optional voice transcription. FLUX is an independent project, not the OpenAI Skydive product.

## Setup

Install Python and Node.js 22.12+ (or Node.js 24 LTS), then from Windows PowerShell:

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` with your own provider keys and models, or configure them through **API Keys** in the HUD. Set `GEMINI_API_KEY` or `NVIDIA_API_KEY` for vision-based PC control; Gemini Live mode requires a Gemini key and a configured Live-compatible model. `GROQ_API_KEY` enables Groq chat and cloud voice transcription. Model availability and account access depend on the provider. Environment variables take precedence over `.env`. Keep keys private and never commit `.env`.

Start FLUX with:

```powershell
python main.py
```

The launcher installs missing npm dependencies and builds the Electron UI when needed. This can require internet access. `python app.py` runs the same launcher. Rebuild/restart after changing the UI or Electron source.

## Using FLUX

Expand the HUD and type a request, use **Listen (6s)**, or start **Live** for Gemini audio/video interaction. The optional wake-word listener is disabled by default; set `WAKE_WORD_ENABLED=true` to enable it. Voice uses Groq when configured, otherwise local faster-whisper; local models may need a first-time download. Spoken audio and screen images sent to a configured cloud provider leave your computer.

The HUD also provides Pause/Resume, Emergency Stop, Screen Aura, settings and a Live Activity Monitor. Mouse takeover can interrupt agent actions when `FLUX_MOUSE_TAKEOVER_GUARD=true`. Pause or stop the agent if it acts on the wrong target.

## Desktop control

The vision agent observes the primary screen, uses Windows UI Automation to find named controls, and can fall back to mouse coordinates or keyboard input. Screenshots are resized and sent to the configured vision provider. Some apps expose incomplete accessibility information; visual targeting can still fail, especially on small controls or custom interfaces.

- Named clicks reject close matches and recheck the target before clicking. Pointer actions check the foreground window and reject targets covered by another window or the FLUX interface when launched through Electron.
- Scrolling requires the exact foreground window title and coordinates inside the intended content area. Wheel input delivery alone does not prove the content moved; check the result in the app.
- The Live Activity Monitor records action attempts, pointer target checks, failures and visual feedback. A screen-change score is only a hint, not proof that the intended action succeeded.
- FLUX operates on the primary display; app, window and multi-monitor coverage is not guaranteed. Observe actions and confirm important results. Sensitive-action confirmation is requested by agent instructions and should not be treated as a complete enforcement boundary.

## Optional services

Weather uses `OPENWEATHER_API_KEY` and `DEFAULT_CITY`. Telegram can be enabled with `TELEGRAM_ENABLED`, `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USER_IDS`. An empty allowlist is for initial `/id` pairing only; add your own user ID before issuing remote tasks. Telegram voice dependencies are listed in `requirements-telegram.txt`.

## Troubleshooting and validation

Use the Live Activity Monitor to inspect provider, input, window-target and scroll verification events. If a window cannot be targeted, focus the intended app and retry with a clear request. A Windows native window-shape workaround is included for a possible white strip when the transparent HUD loses focus; it trims the outer shadow and requires live verification on your system.

Relevant checks from the project root:

```powershell
python -m unittest discover -s tests -p test_os_control.py
python -m unittest discover -s tests -p test_hybrid_brain.py
python -m unittest discover -s tests -p test_live_session.py
cd flux-ui
npm.cmd run typecheck
```

These tests do not establish real-world click accuracy, provider availability, or successful operation in every app. Verify changes in an actual Windows session.
