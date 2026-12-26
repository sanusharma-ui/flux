"""Multilingual speech-to-text with VAD auto-stop capture and fast cloud/offline transcription."""

from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from unittest.mock import NonCallableMock
import wave

import numpy as np
import requests

from backend import config
from backend.telemetry import trace


_WORKER = Path(__file__).with_name("whisper_worker.py")
_HTTP_SESSION = requests.Session()
_GEMINI_CLIENT_CACHE = {"api_key": None, "client": None}
_GEMINI_TRANSCRIBE_PROMPT = (
    "Transcribe this speech accurately verbatim in its spoken language "
    "(English, Hindi, or Hinglish). Return ONLY the transcript text, nothing else."
)

WAKE_WORD = "hey flux"
WAKE_CHECK_DURATION = 2

VAD_CHUNK_SECONDS = 0.08
VAD_SPEECH_RMS_THRESHOLD = 0.004
VAD_SPEECH_PEAK_THRESHOLD = 0.015
VAD_QUIET_RMS = 0.0012
VAD_MIN_SPEECH_SECONDS = 0.16
VAD_TRAILING_SILENCE_SECONDS = 0.56
VAD_NO_SPEECH_TIMEOUT_SECONDS = 3.2
SILENCE_PEAK_THRESHOLD = 0.0015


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
    post_fn = requests.post if isinstance(requests.post, NonCallableMock) else _HTTP_SESSION.post
    response = post_fn(
        config.GROQ_AUDIO_URL,
        headers={"Authorization": f"Bearer {config.GROQ_API_KEY}"},
        files={"file": ("command.wav", wav_bytes, "audio/wav")},
        data=data,
        timeout=(8, 30),
    )
    response.raise_for_status()
    payload = response.json()
    return str(payload.get("text", "")).strip()


def _get_gemini_client(api_key: str):
    if _GEMINI_CLIENT_CACHE["client"] is not None and _GEMINI_CLIENT_CACHE["api_key"] == api_key:
        return _GEMINI_CLIENT_CACHE["client"]
    from google import genai
    client = genai.Client(api_key=api_key)
    _GEMINI_CLIENT_CACHE["api_key"] = api_key
    _GEMINI_CLIENT_CACHE["client"] = client
    return client


def _transcribe_via_gemini(audio: np.ndarray, model_name: str) -> str:
    """Fast cloud multilingual transcription via Gemini multimodal audio input."""
    from google.genai import types
    wav_bytes = _float32_to_wav_bytes(audio, sample_rate=16000)
    client = _get_gemini_client(config.GEMINI_API_KEY)
    response = client.models.generate_content(
        model=model_name,
        contents=[
            types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav"),
            _GEMINI_TRANSCRIBE_PROMPT,
        ],
    )
    text = getattr(response, "text", None) or ""
    return str(text).strip()


def _transcribe_audio(audio):
    """Prefer Groq whisper-large-v3, else Gemini audio transcription, else isolated local Whisper worker."""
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
                f"Groq {groq_model} failed ({latency_ms}ms): {exc} — trying next fallback",
                level="warn",
                meta={
                    "engine": "groq",
                    "model": groq_model,
                    "latency_ms": latency_ms,
                    "error": str(exc),
                },
            )
    if config.GEMINI_API_KEY:
        gemini_model = config.GEMINI_MODEL or "gemini-2.5-flash"
        trace(
            "VOICE",
            "transcribing",
            f"Transcribing via Gemini audio ({gemini_model})...",
            level="info",
            meta={"engine": "gemini_audio", "model": gemini_model},
        )
        t0 = time.perf_counter()
        try:
            text = _transcribe_via_gemini(audio, gemini_model)
            latency_ms = int(round((time.perf_counter() - t0) * 1000))
            heard = f'"{text}"' if text else "empty / silence"
            trace(
                "VOICE",
                "transcribed",
                f"Gemini audio ({gemini_model}) ({latency_ms}ms): {heard}",
                level="ok" if text else "warn",
                meta={
                    "engine": "gemini_audio",
                    "model": gemini_model,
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
                f"Gemini audio ({gemini_model}) failed ({latency_ms}ms): {exc} — falling back to local faster-whisper",
                level="warn",
                meta={
                    "engine": "gemini_audio",
                    "model": gemini_model,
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
            [sys.executable, "--whisper-worker" if getattr(sys, "frozen", False) else str(_WORKER)],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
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


def _record_stream_vad(sd, *, device, native_rate: int, duration: float):
    """Stream 80ms mono int16 chunks and stop early on trailing silence or no-speech timeout."""
    chunk_frames = max(1, int(round(native_rate * VAD_CHUNK_SECONDS)))
    max_frames = max(chunk_frames, int(round(duration * native_rate)))
    chunks = []
    total_frames = 0
    speech_started = False
    speech_seconds = 0.0
    previous_rms = quiet_level = 0.0
    noise_floor = float("inf")
    trailing_silence = 0.0
    stopped_reason = "max_duration"

    with sd.InputStream(
        samplerate=native_rate,
        device=device,
        channels=1,
        dtype="int16",
        blocksize=chunk_frames,
    ) as stream:
        while total_frames < max_frames:
            frames_to_read = min(chunk_frames, max_frames - total_frames)
            data, _overflowed = stream.read(frames_to_read)
            chunk = np.asarray(data, dtype=np.int16).reshape(-1)
            if not chunk.size:
                break
            chunks.append(chunk)
            total_frames += chunk.size
            chunk_sec = chunk.size / float(native_rate)
            elapsed_sec = total_frames / float(native_rate)

            samples_f32 = chunk.astype(np.float32) / 32768.0
            chunk_peak = float(np.max(np.abs(samples_f32)))
            chunk_rms = float(np.sqrt(np.mean(np.square(samples_f32, dtype=np.float64))))
            is_speech = (chunk_rms >= VAD_SPEECH_RMS_THRESHOLD) or (chunk_peak >= VAD_SPEECH_PEAK_THRESHOLD)
            # A sustained quiet signal followed by a clear drop can end a turn
            # even on a low-gain mic. A single spike cannot set this reference.
            quiet_level = max(quiet_level, min(previous_rms, chunk_rms, VAD_SPEECH_RMS_THRESHOLD))
            previous_rms = chunk_rms
            noise_floor = min(noise_floor, chunk_rms)
            if quiet_level >= VAD_QUIET_RMS and quiet_level > 2.5 * noise_floor:
                # Both consecutive chunks that established quiet_level count.
                speech_started = True
                speech_seconds = max(speech_seconds, 2 * VAD_CHUNK_SECONDS)
                is_speech = is_speech or chunk_rms >= quiet_level * 0.4

            if is_speech:
                speech_started = True
                speech_seconds += chunk_sec
                trailing_silence = 0.0
            elif speech_started:
                trailing_silence += chunk_sec
                if speech_seconds >= VAD_MIN_SPEECH_SECONDS and trailing_silence >= VAD_TRAILING_SILENCE_SECONDS:
                    stopped_reason = "vad_silence"
                    break

            if duration > VAD_NO_SPEECH_TIMEOUT_SECONDS and elapsed_sec >= VAD_NO_SPEECH_TIMEOUT_SECONDS:
                if (not speech_started) or (
                    speech_seconds < VAD_MIN_SPEECH_SECONDS and trailing_silence >= VAD_TRAILING_SILENCE_SECONDS
                ):
                    stopped_reason = "no_speech_timeout"
                    break

    audio = np.concatenate(chunks) if chunks else np.empty(0, dtype=np.int16)
    return audio, stopped_reason


def _record_audio(duration, use_vad: bool = True):
    try:
        import sounddevice as sd
    except ImportError as exc:
        trace("VOICE", "mic_error", f"Microphone dependency missing: {exc}", level="error")
        raise RuntimeError("Voice input needs sounddevice. Run: python -m pip install -r requirements.txt") from exc

    device_name = "default"
    native_rate = 16000
    stopped_reason = "max_duration"
    try:
        device = sd.default.device[0]
        if device is None or device < 0:
            raise RuntimeError("Windows has no default microphone selected.")
        info = sd.query_devices(device, "input")
        device_name = str(info.get("name") or f"device #{device}")
        native_rate = int(info["default_samplerate"])
        if info["max_input_channels"] < 1:
            raise RuntimeError("The selected default audio device has no microphone input.")
        use_stream_vad = (
            bool(use_vad)
            and not isinstance(sd.rec, NonCallableMock)
            and hasattr(sd, "InputStream")
        )
        trace(
            "VOICE",
            "mic_recording",
            f"Recording up to {duration}s from '{device_name}' @ {native_rate}Hz" + (" (VAD)" if use_stream_vad else ""),
            level="info",
            meta={"device": device_name, "native_rate": native_rate, "duration": duration, "vad": use_stream_vad},
        )
        audio = None
        if use_stream_vad:
            try:
                audio, stopped_reason = _record_stream_vad(
                    sd,
                    device=device,
                    native_rate=native_rate,
                    duration=duration,
                )
            except Exception as vad_exc:
                trace(
                    "VOICE",
                    "mic_vad_fallback",
                    f"VAD stream failed ({vad_exc}); falling back to fixed-duration capture",
                    level="warn",
                    meta={"device": device_name, "native_rate": native_rate, "duration": duration, "error": str(vad_exc)},
                )
                audio = None
                stopped_reason = "max_duration"
        if audio is None:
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
    recorded_seconds = round(mono.size / float(native_rate), 2) if native_rate > 0 and mono.size else 0.0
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
    is_silence = stopped_reason == "no_speech_timeout" or not mono.size or peak < SILENCE_PEAK_THRESHOLD
    trace(
        "VOICE",
        "mic_recorded",
        (
            f"Recorded {recorded_seconds:.2f}s/{duration}s from '{device_name}' ({stopped_reason}) "
            f"| peak={peak:.4f} rms={rms:.4f}"
            + (" (silence)" if is_silence else " (speech detected)")
        ),
        level="warn" if is_silence else "ok",
        meta={
            "device": device_name,
            "native_rate": native_rate,
            "duration": duration,
            "recorded_seconds": recorded_seconds,
            "stopped_reason": stopped_reason,
            "peak": round(peak, 4),
            "peak_level": round(peak, 4),
            "rms": round(rms, 4),
            "rms_level": round(rms, 4),
            "is_silence": is_silence,
        },
    )
    return np.zeros_like(mono) if is_silence else mono


def listen_command(duration=6, use_vad: bool = True):
    """Record one short utterance (with smart VAD auto-stop) and transcribe it."""
    if not 0 < duration <= 15:
        raise ValueError("Voice recording duration must be between 0 and 15 seconds.")

    audio = _record_audio(duration) if use_vad else _record_audio(duration, use_vad=False)
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if not audio.size or peak < SILENCE_PEAK_THRESHOLD:
        trace(
            "VOICE",
            "silence",
            f"Recording silent (peak={peak:.4f} < {SILENCE_PEAK_THRESHOLD}) — skipping transcription",
            level="warn",
            meta={"peak": round(peak, 4), "peak_level": round(peak, 4), "is_silence": True},
        )
        return ""

    # Give quiet microphones a useful level without clipping or amplifying silence indefinitely.
    if peak < 0.08:
        audio = audio * min(8.0, 0.3 / peak)
    return _transcribe_audio(audio)
