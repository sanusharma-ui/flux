"""Multilingual speech-to-text using whisper-large-v3 (Groq Audio API when configured, else local faster-whisper)."""

from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import wave

import numpy as np
import requests

from backend import config
from backend.telemetry import trace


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
        groq_model = config.WHISPER_MODEL or "whisper-large-v3"
        if groq_model.lower() == "large-v3":
            groq_model = "whisper-large-v3"
        elif groq_model.lower() == "large-v3-turbo":
            groq_model = "whisper-large-v3-turbo"
        trace(
            "VOICE",
            "transcribing",
            f"Transcribing via Groq {groq_model}...",
            level="info",
            meta={"engine": "groq", "model": groq_model},
        )
        t0 = time.perf_counter()
        try:
            text = _transcribe_via_groq(audio)
            latency_ms = int(round((time.perf_counter() - t0) * 1000))
            heard = f'"{text}"' if text else "empty / silence"
            trace(
                "VOICE",
                "transcribed",
                f"Groq {groq_model} ({latency_ms}ms): {heard}",
                level="ok" if text else "warn",
                meta={
                    "engine": "groq",
                    "model": groq_model,
                    "latency_ms": latency_ms,
                    "transcript": text,
                    "empty": not bool(text),
                },
            )
            return text
        except Exception as exc:
            latency_ms = int(round((time.perf_counter() - t0) * 1000))
            trace(
                "VOICE",
                "transcribe_fallback",
                f"Groq {groq_model} failed ({latency_ms}ms): {exc} — falling back to local faster-whisper",
                level="warn",
                meta={
                    "engine": "groq",
                    "model": groq_model,
                    "latency_ms": latency_ms,
                    "error": str(exc),
                },
            )

    root = _WORKER.parents[2]
    local_model = config.WHISPER_MODEL or "whisper-large-v3"
    env = os.environ.copy()
    env["FLUX_WHISPER_MODEL"] = local_model
    env["FLUX_WHISPER_LANGUAGE"] = config.WHISPER_LANGUAGE or ""
    trace(
        "VOICE",
        "transcribing",
        f"Transcribing via Local faster-whisper ({local_model})...",
        level="info",
        meta={"engine": "local_faster_whisper", "model": local_model},
    )
    t0 = time.perf_counter()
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
        latency_ms = int(round((time.perf_counter() - t0) * 1000))
        trace(
            "VOICE",
            "transcribe_error",
            f"Local faster-whisper ({local_model}) timed out after {latency_ms}ms",
            level="error",
            meta={"engine": "local_faster_whisper", "model": local_model, "latency_ms": latency_ms},
        )
        raise RuntimeError("Whisper took too long to transcribe this recording. Please try again.") from exc
    except OSError as exc:
        latency_ms = int(round((time.perf_counter() - t0) * 1000))
        trace(
            "VOICE",
            "transcribe_error",
            f"Local faster-whisper ({local_model}) failed to start: {exc}",
            level="error",
            meta={"engine": "local_faster_whisper", "model": local_model, "latency_ms": latency_ms},
        )
        raise RuntimeError(f"Could not start the isolated Whisper worker: {exc}") from exc

    latency_ms = int(round((time.perf_counter() - t0) * 1000))
    try:
        response = json.loads(result.stdout.decode("utf-8").strip().splitlines()[-1])
    except (UnicodeDecodeError, json.JSONDecodeError, IndexError) as exc:
        detail = result.stderr.decode("utf-8", errors="replace")[-1200:].strip()
        msg = (
            "Whisper worker stopped unexpectedly"
            + (f" (exit {result.returncode})" if result.returncode else "")
            + (f": {detail}" if detail else ".")
        )
        trace(
            "VOICE",
            "transcribe_error",
            f"Local faster-whisper ({local_model}) error ({latency_ms}ms): {msg}",
            level="error",
            meta={"engine": "local_faster_whisper", "model": local_model, "latency_ms": latency_ms},
        )
        raise RuntimeError(msg) from exc
    if result.returncode or "error" in response:
        err_msg = response.get("error") or "Whisper worker exited unexpectedly."
        trace(
            "VOICE",
            "transcribe_error",
            f"Local faster-whisper ({local_model}) error ({latency_ms}ms): {err_msg}",
            level="error",
            meta={"engine": "local_faster_whisper", "model": local_model, "latency_ms": latency_ms},
        )
        raise RuntimeError(err_msg)
    text = response.get("text", "")
    heard = f'"{text}"' if text else "empty / silence"
    trace(
        "VOICE",
        "transcribed",
        f"Local faster-whisper ({local_model}) ({latency_ms}ms): {heard}",
        level="ok" if text else "warn",
        meta={
            "engine": "local_faster_whisper",
            "model": local_model,
            "latency_ms": latency_ms,
            "transcript": text,
            "empty": not bool(text),
        },
    )
    return text


def _record_audio(duration):
    try:
        import sounddevice as sd
    except ImportError as exc:
        trace("VOICE", "mic_error", f"Microphone dependency missing: {exc}", level="error")
        raise RuntimeError("Voice input needs sounddevice. Run: python -m pip install -r requirements.txt") from exc

    device_name = "default"
    native_rate = 16000
    try:
        device = sd.default.device[0]
        if device is None or device < 0:
            raise RuntimeError("Windows has no default microphone selected.")
        info = sd.query_devices(device, "input")
        device_name = str(info.get("name") or f"device #{device}")
        native_rate = int(info["default_samplerate"])
        if info["max_input_channels"] < 1:
            raise RuntimeError("The selected default audio device has no microphone input.")
        trace(
            "VOICE",
            "mic_recording",
            f"Recording {duration}s from '{device_name}' @ {native_rate}Hz",
            level="info",
            meta={"device": device_name, "native_rate": native_rate, "duration": duration},
        )
        audio = sd.rec(
            int(duration * native_rate),
            samplerate=native_rate,
            device=device,
            channels=1,
            dtype="int16",
        )
        sd.wait()
    except Exception as exc:
        trace(
            "VOICE",
            "mic_error",
            f"Microphone recording failed ({device_name}): {exc}",
            level="error",
            meta={"device": device_name, "native_rate": native_rate, "duration": duration},
        )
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
    peak = float(np.max(np.abs(mono))) if mono.size else 0.0
    rms = float(np.sqrt(np.mean(np.square(mono, dtype=np.float64)))) if mono.size else 0.0
    is_silence = (not mono.size) or (peak < 0.003)
    trace(
        "VOICE",
        "mic_recorded",
        (
            f"Recorded {duration}s from '{device_name}' | peak={peak:.4f} rms={rms:.4f}"
            + (" (silence)" if is_silence else " (speech detected)")
        ),
        level="warn" if is_silence else "ok",
        meta={
            "device": device_name,
            "native_rate": native_rate,
            "duration": duration,
            "peak": round(peak, 4),
            "peak_level": round(peak, 4),
            "rms": round(rms, 4),
            "rms_level": round(rms, 4),
            "is_silence": is_silence,
        },
    )
    return mono


def listen_command(duration=6):
    """Record one short utterance and transcribe it using whisper-large-v3."""
    if not 0 < duration <= 15:
        raise ValueError("Voice recording duration must be between 0 and 15 seconds.")

    audio = _record_audio(duration)
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if not audio.size or peak < 0.003:
        trace(
            "VOICE",
            "silence",
            f"Recording silent (peak={peak:.4f} < 0.003) — skipping transcription",
            level="warn",
            meta={"peak": round(peak, 4), "peak_level": round(peak, 4), "is_silence": True},
        )
        return ""

    return _transcribe_audio(audio)
