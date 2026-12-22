# FLUX Voice & Unified Input Engine (`backend/voiceEngine`)

Self-contained speech-to-text + unified semantic intent layer shared across **Voice (Mic / Wake Word / Telegram)** and **Chat Panel** inputs.

## Architecture

- `models.py` — Typed contracts (`UserIntent`, `TranscriptResult`, `VoiceConfig`, `InputSource`, `IntentDomain`, `ActionKind`).
- `semantic_intent.py` — Zero-hardcode multilingual `SemanticIntentParser` that normalizes both Voice transcripts and Chat messages into a single `UserIntent` (used by Chat, Browser Engine, Desktop OS Control, and future Windows Settings).
- `stt.py` — VAD auto-stop mic capture (`sounddevice`) with automatic fallback chain: **Groq (`whisper-large-v3`) → Gemini audio → isolated local `whisper_worker.py`**.
- `whisper_worker.py` — Isolated CPU `faster-whisper` subprocess so native CTranslate2 threads cannot crash the host process.
- `telegram_voice.py` — Bounded OGG/Opus local voice-note transcription via PyAV + `faster-whisper`.

## Design Principle

- **Voice & Chat Sync:** Both input channels pass through the exact same `SemanticIntentParser`.
- **Zero Phrase Hardcoding:** No brittle action/target regexes — meaning, domain, action kind, and target concept are extracted semantically so Browser Engine, Desktop Control, and future Windows Settings all work as one team.
