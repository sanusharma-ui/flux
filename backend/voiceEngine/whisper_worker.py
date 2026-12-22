"""Standalone Whisper process so CTranslate2 native threads cannot terminate the Qt host."""

import contextlib
import json
import os
import sys

import numpy as np


def _resolve_local_model_id(raw_name: str) -> str:
    clean = (raw_name or "").strip()
    low = clean.lower()
    if not clean or low in {"whisper-large-v3", "large-v3"}:
        return "large-v3"
    if low in {"whisper-large-v3-turbo", "large-v3-turbo", "turbo"}:
        return "large-v3-turbo"
    if low in {"tiny.en", "faster-whisper-tiny.en"}:
        return "Systran/faster-whisper-tiny.en"
    return clean


def transcribe(audio):
    from faster_whisper import WhisperModel

    model_id = _resolve_local_model_id(os.environ.get("FLUX_WHISPER_MODEL", "whisper-large-v3"))
    language = os.environ.get("FLUX_WHISPER_LANGUAGE", "").strip() or None

    model = WhisperModel(
        model_id,
        device="cpu",
        compute_type="int8",
        cpu_threads=max(1, min(os.cpu_count() or 1, 4)),
        num_workers=1,
    )
    with contextlib.redirect_stdout(sys.stderr):
        segments, _info = model.transcribe(
            audio,
            language=language,
            task="transcribe",
            beam_size=1,
            temperature=0.0,
            condition_on_previous_text=False,
            vad_filter=True,
            initial_prompt="Open Chrome, WhatsApp, Notepad, YouTube, search Google, Hindi Hinglish English commands.",
        )
        return " ".join(segment.text.strip() for segment in segments if segment.text.strip())


def main():
    try:
        raw_audio = sys.stdin.buffer.read()
        if len(raw_audio) % 4:
            raise ValueError("Invalid audio data received by Whisper worker.")
        transcript = transcribe(np.frombuffer(raw_audio, dtype="<f4"))
        result = {"text": transcript}
    except Exception as exc:
        result = {"error": f"Whisper could not transcribe this recording: {exc}"}
    print(json.dumps(result, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
