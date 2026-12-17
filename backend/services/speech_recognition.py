"""Multilingual speech-to-text using whisper-large-v3 (Groq Audio API when configured, else local faster-whisper)."""

from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import wave

import numpy as np
import requests

from backend import config


_WORKER = Path(__file__).with_name("whisper_worker.py")
WAKE_WORD = "hey flux"
WAKE_CHECK_DURATION = 2


def wake_word_matches(text):
    """Return whether a transcript contains the configured wake phrase."""
    normalized = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    return WAKE_WORD in normalized


def wake_word_loop(stop_event, paused_event, on_wake, on_error):
    """Continuously transcribe short microphone windows until stopped."""
    while not stop_event.is_set():
        if paused_event.wait(0.1):
            continue
        try:
            transcript = listen_command(WAKE_CHECK_DURATION)
        except RuntimeError as exc:
            on_error(str(exc))
            stop_event.wait(5)
            continue
        if wake_word_matches(transcript):
            paused_event.set()
            on_wake(transcript)


def _float32_to_wav_bytes(audio: np.ndarray, sample_rate: int = 16000) -> bytes:
    clipped = np.clip(np.asarray(audio, dtype=np.float32), -1.0, 1.0)
    pcm16 = (clipped * 32767.0).astype("<i2")
    buf = BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


def _transcribe_via_groq(audio: np.ndarray) -> str:
    """Fast cloud multilingual transcription via Groq's whisper-large-v3 endpoint."""
    wav_bytes = _float32_to_wav_bytes(audio, sample_rate=16000)
    model_name = config.WHISPER_MODEL or "whisper-large-v3"
    if model_name.lower() == "large-v3":
        model_name = "whisper-large-v3"
    elif model_name.lower() == "large-v3-turbo":
        model_name = "whisper-large-v3-turbo"
    data = {"model": model_name, "temperature": "0"}
    if config.WHISPER_LANGUAGE:
        data["language"] = config.WHISPER_LANGUAGE
    response = requests.post(
        config.GROQ_AUDIO_URL,
        headers={"Authorization": f"Bearer {config.GROQ_API_KEY}"},
        files={"file": ("command.wav", wav_bytes, "audio/wav")},
        data=data,
        timeout=(8, 30),
    )
    response.raise_for_status()
    payload = response.json()
    return str(payload.get("text", "")).strip()


def _transcribe_audio(audio):
    """Prefer Groq whisper-large-v3 when GROQ_API_KEY is set; otherwise run isolated local Whisper worker."""
    if config.GROQ_API_KEY and config.WHISPER_MODEL.lower() in {
        "whisper-large-v3",
        "whisper-large-v3-turbo",
        "large-v3",
        "large-v3-turbo",
    }:
        try:
            return _transcribe_via_groq(audio)
        except Exception:
            # Fall back to isolated local Whisper worker if Groq audio is unavailable.
            pass

    root = _WORKER.parents[2]
    env = os.environ.copy()
    env["FLUX_WHISPER_MODEL"] = config.WHISPER_MODEL or "whisper-large-v3"
    env["FLUX_WHISPER_LANGUAGE"] = config.WHISPER_LANGUAGE or ""
    try:
        result = subprocess.run(
            [sys.executable, str(_WORKER)],
            input=np.asarray(audio, dtype="<f4").tobytes(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=root,
            env=env,
            timeout=180,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Whisper took too long to transcribe this recording. Please try again.") from exc
    except OSError as exc:
        raise RuntimeError(f"Could not start the isolated Whisper worker: {exc}") from exc

    try:
        response = json.loads(result.stdout.decode("utf-8").strip().splitlines()[-1])
    except (UnicodeDecodeError, json.JSONDecodeError, IndexError) as exc:
        detail = result.stderr.decode("utf-8", errors="replace")[-1200:].strip()
        raise RuntimeError(
            "Whisper worker stopped unexpectedly"
            + (f" (exit {result.returncode})" if result.returncode else "")
            + (f": {detail}" if detail else ".")
        ) from exc
    if result.returncode or "error" in response:
        raise RuntimeError(response.get("error") or "Whisper worker exited unexpectedly.")
    return response.get("text", "")


def _record_audio(duration):
    try:
        import sounddevice as sd
    except ImportError as exc:
        raise RuntimeError("Voice input needs sounddevice. Run: python -m pip install -r requirements.txt") from exc

    try:
        device = sd.default.device[0]
        if device is None or device < 0:
            raise RuntimeError("Windows has no default microphone selected.")
        info = sd.query_devices(device, "input")
        native_rate = int(info["default_samplerate"])
        if info["max_input_channels"] < 1:
            raise RuntimeError("The selected default audio device has no microphone input.")
        audio = sd.rec(
            int(duration * native_rate),
            samplerate=native_rate,
            device=device,
            channels=1,
            dtype="int16",
        )
        sd.wait()
    except Exception as exc:
        raise RuntimeError(
            f"Microphone unavailable: {exc}. Check Windows Settings > Privacy & security > Microphone, "
            "allow desktop apps to access the microphone, and select a working input in Sound settings."
        ) from exc

    mono = np.asarray(audio).reshape(-1)
    if native_rate != 16000 and mono.size:
        source_positions = np.arange(mono.size, dtype=np.float64) / native_rate
        output_count = int(round(mono.size * 16000 / native_rate))
        output_positions = np.arange(output_count, dtype=np.float64) / 16000
        mono = np.interp(output_positions, source_positions, mono).astype(np.float32)
    else:
        mono = mono.astype(np.float32)
    mono /= 32768.0
    return mono


def listen_command(duration=6):
    """Record one short utterance and transcribe it using whisper-large-v3."""
    if not 0 < duration <= 15:
        raise ValueError("Voice recording duration must be between 0 and 15 seconds.")

    audio = _record_audio(duration)
    if not audio.size or float(np.max(np.abs(audio))) < 0.003:
        return ""

    return _transcribe_audio(audio)
