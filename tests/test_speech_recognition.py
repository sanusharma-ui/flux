import io
import json
import threading
import unittest
import wave
from unittest.mock import Mock, patch

import numpy as np
import sounddevice as sd

from backend import config
from backend.voiceEngine import stt as speech
from backend.voiceEngine import whisper_worker


class SpeechRecognitionTests(unittest.TestCase):
    def setUp(self):
        self.device = type("AudioDefaults", (), {"device": (1, 4)})()
        self.audio = np.full(6 * 44100, 4096, dtype=np.int16)
        self.record_patch = patch.object(sd, "rec", return_value=self.audio)
        self.patches = [
            # A local fallback test must never use a configured cloud credential.
            patch.object(config, "GEMINI_API_KEY", ""),
            patch.object(config, "GROQ_API_KEY", ""),
            patch.object(sd, "default", self.device),
            patch.object(sd, "query_devices", return_value={"default_samplerate": 44100, "max_input_channels": 2}),
            self.record_patch,
            patch.object(sd, "wait"),
        ]
        for item in self.patches:
            started = item.start()
            if item is self.record_patch:
                self.record = started

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()

    def test_records_native_rate_and_passes_resampled_english_audio(self):
        transcribe = Mock(return_value="open calculator")
        with patch.object(speech, "_transcribe_audio", transcribe):
            self.assertEqual(speech.listen_command(), "open calculator")
        self.record.assert_called_once_with(6 * 44100, samplerate=44100, device=1,
                                            channels=1, dtype="int16")
        audio = transcribe.call_args.args[0]
        self.assertEqual(audio.shape, (6 * 16000,))
        self.assertAlmostEqual(float(audio.mean()), 0.125, places=3)

    def test_worker_failure_is_reported_without_affecting_backend_process(self):
        with patch.object(speech, "_record_audio", return_value=np.full(16000, 0.1, dtype=np.float32)):
            with patch.object(speech, "_transcribe_audio", side_effect=RuntimeError("worker crashed")):
                with self.assertRaisesRegex(RuntimeError, "worker crashed"):
                    speech.listen_command()

    def test_reports_windows_microphone_permission_guidance(self):
        with patch.object(sd, "rec", side_effect=RuntimeError("device busy")):
            with self.assertRaisesRegex(RuntimeError, "Privacy & security > Microphone"):
                speech.listen_command()

    def test_ignores_silence_without_loading_model(self):
        with patch.object(speech, "_record_audio", return_value=np.zeros(16000, dtype=np.float32)):
            with patch.object(speech, "_transcribe_audio") as transcribe:
                self.assertEqual(speech.listen_command(), "")
                transcribe.assert_not_called()

    def test_quiet_recording_is_amplified_before_transcription(self):
        audio = np.full(16000, 0.002, dtype=np.float32)
        with patch.object(speech, "_record_audio", return_value=audio), \
             patch.object(speech, "_transcribe_audio", return_value="open") as transcribe:
            self.assertEqual(speech.listen_command(), "open")
        self.assertAlmostEqual(float(transcribe.call_args.args[0][0]), 0.016, places=4)

    def test_quiet_short_utterance_stops_without_waiting_for_timeout(self):
        rate = 16000
        class QuietStream:
            def __enter__(self):
                self.reads = 0
                return self

            def __exit__(self, *_args):
                return False

            def read(self, frames):
                self.reads += 1
                level = 90 if self.reads <= 3 else 12
                return np.full((frames, 1), level, dtype=np.int16), False

        with patch.object(sd, "InputStream", return_value=QuietStream()):
            audio, reason = speech._record_stream_vad(sd, device=1, native_rate=rate, duration=6)
        self.assertEqual(reason, "vad_silence")
        self.assertAlmostEqual(len(audio) / rate, 0.8)

    def test_steady_low_noise_and_one_spike_do_not_trigger_transcription(self):
        stream = Mock()
        def read(frames):
            level = 900 if stream.read.call_count == 5 else 80
            return np.full((frames, 1), level, dtype=np.int16), False
        stream.read.side_effect = read
        with patch.object(sd, "rec", lambda *args, **kwargs: self.fail("unexpected fallback")), \
             patch.object(sd, "InputStream") as source, patch.object(speech, "_transcribe_audio") as transcribe:
            source.return_value.__enter__.return_value = stream
            self.assertEqual(speech.listen_command(), "")
            transcribe.assert_not_called()

    def test_rejects_unbounded_recording_time(self):
        with self.assertRaisesRegex(ValueError, "between 0 and 15"):
            speech.listen_command(100)

    def test_wake_word_matches_punctuation_and_case(self):
        self.assertTrue(speech.wake_word_matches("Hey, Flux!"))
        self.assertTrue(speech.wake_word_matches("HEY FLUX"))
        self.assertFalse(speech.wake_word_matches("Flux, tell me the weather"))

    def test_wake_word_loop_pauses_after_detection(self):
        stop = threading.Event()
        paused = threading.Event()
        with patch.object(speech, "listen_command", return_value="Hey Flux"):
            speech.wake_word_loop(stop, paused, lambda _: stop.set(), lambda _: self.fail("unexpected microphone error"))
        self.assertTrue(paused.is_set())

    def test_groq_whisper_large_v3_transcription_path(self):
        audio = np.linspace(-0.5, 0.5, 16000, dtype=np.float32)
        mock_response = Mock()
        mock_response.json.return_value = {"text": "  नमस्ते FLUX open chrome  "}
        mock_response.raise_for_status.return_value = None

        with patch.object(config, "GROQ_API_KEY", "gsk_test_key"), \
             patch.object(config, "WHISPER_MODEL", "whisper-large-v3"), \
             patch.object(config, "WHISPER_LANGUAGE", "hi"), \
             patch.object(speech.requests, "post", return_value=mock_response) as post_mock:
            transcript = speech._transcribe_audio(audio)

        self.assertEqual(transcript, "नमस्ते FLUX open chrome")
        post_mock.assert_called_once()
        args, kwargs = post_mock.call_args
        self.assertEqual(args[0], config.GROQ_AUDIO_URL)
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer gsk_test_key"})
        self.assertEqual(kwargs["data"], {"model": "whisper-large-v3", "temperature": "0", "language": "hi"})
        filename, wav_bytes, mime = kwargs["files"]["file"]
        self.assertEqual((filename, mime), ("command.wav", "audio/wav"))
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertEqual(wf.getnframes(), 16000)

    def test_groq_normalizes_large_v3_aliases_and_omits_empty_language(self):
        audio = np.full(8000, 0.25, dtype=np.float32)
        mock_response = Mock()
        mock_response.json.return_value = {"text": "open settings"}
        mock_response.raise_for_status.return_value = None

        for raw_model, expected_model in [
            ("large-v3", "whisper-large-v3"),
            ("large-v3-turbo", "whisper-large-v3-turbo"),
        ]:
            with patch.object(config, "GROQ_API_KEY", "gsk_test_key"), \
                 patch.object(config, "WHISPER_MODEL", raw_model), \
                 patch.object(config, "WHISPER_LANGUAGE", ""), \
                 patch.object(speech.requests, "post", return_value=mock_response) as post_mock:
                self.assertEqual(speech._transcribe_audio(audio), "open settings")
            self.assertEqual(post_mock.call_args.kwargs["data"], {"model": expected_model, "temperature": "0"})

    def test_groq_failure_falls_back_to_local_whisper_worker(self):
        audio = np.full(8000, 0.2, dtype=np.float32)
        fake_proc = Mock(returncode=0, stdout=json.dumps({"text": "fallback transcript"}).encode("utf-8"), stderr=b"")

        with patch.object(config, "GROQ_API_KEY", "gsk_test_key"), \
             patch.object(config, "WHISPER_MODEL", "whisper-large-v3"), \
             patch.object(config, "WHISPER_LANGUAGE", "en"), \
             patch.object(speech.requests, "post", side_effect=RuntimeError("network down")), \
             patch.object(speech.subprocess, "run", return_value=fake_proc) as run_mock:
            transcript = speech._transcribe_audio(audio)

        self.assertEqual(transcript, "fallback transcript")
        run_mock.assert_called_once()
        env = run_mock.call_args.kwargs["env"]
        self.assertEqual(env["FLUX_WHISPER_MODEL"], "whisper-large-v3")
        self.assertEqual(env["FLUX_WHISPER_LANGUAGE"], "en")

    def test_local_whisper_worker_model_id_mapping(self):
        self.assertEqual(whisper_worker._resolve_local_model_id("whisper-large-v3"), "large-v3")
        self.assertEqual(whisper_worker._resolve_local_model_id("large-v3"), "large-v3")
        self.assertEqual(whisper_worker._resolve_local_model_id(""), "large-v3")
        self.assertEqual(whisper_worker._resolve_local_model_id("whisper-large-v3-turbo"), "large-v3-turbo")
        self.assertEqual(whisper_worker._resolve_local_model_id("large-v3-turbo"), "large-v3-turbo")
        self.assertEqual(whisper_worker._resolve_local_model_id("turbo"), "large-v3-turbo")
        self.assertEqual(whisper_worker._resolve_local_model_id("tiny.en"), "Systran/faster-whisper-tiny.en")
        self.assertEqual(whisper_worker._resolve_local_model_id("base"), "base")

    def test_vad_auto_stop_on_trailing_silence(self):
        native_rate = 16000
        chunk_frames = int(round(native_rate * speech.VAD_CHUNK_SECONDS))
        # 6 speech chunks (~0.48s >= 0.35s min speech) followed by plenty of silence chunks
        speech_chunk = np.full((chunk_frames, 1), 8000, dtype=np.int16)
        silence_chunk = np.zeros((chunk_frames, 1), dtype=np.int16)
        read_calls = {"count": 0}

        class FakeStream:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, frames):
                idx = read_calls["count"]
                read_calls["count"] += 1
                src = speech_chunk if idx < 6 else silence_chunk
                return src[:frames].copy(), False

        rec_called = []

        def fake_rec(*args, **kwargs):
            rec_called.append((args, kwargs))
            return np.zeros(native_rate, dtype=np.int16)

        traces = []
        with patch.object(sd, "query_devices", return_value={"name": "Test Mic", "default_samplerate": native_rate, "max_input_channels": 1}), \
             patch.object(sd, "rec", fake_rec), \
             patch.object(sd, "InputStream", return_value=FakeStream()), \
             patch.object(speech, "trace", side_effect=lambda *a, **kw: traces.append((a, kw))):
            audio = speech._record_audio(6, use_vad=True)

        self.assertEqual(rec_called, [])
        # Should stop right after ~0.48s speech + ~0.65s trailing silence (~1.2s), well under 6s
        recorded_sec = audio.size / float(native_rate)
        self.assertGreater(recorded_sec, 1.0)
        self.assertLess(recorded_sec, 2.0)
        recorded_traces = [kw for a, kw in traces if len(a) >= 2 and a[1] == "mic_recorded"]
        self.assertEqual(len(recorded_traces), 1)
        self.assertEqual(recorded_traces[0]["meta"]["stopped_reason"], "vad_silence")

    def test_vad_no_speech_early_timeout(self):
        native_rate = 16000

        class SilentStream:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, frames):
                return np.zeros((frames, 1), dtype=np.int16), False

        def fake_rec(*_args, **_kwargs):
            self.fail("sd.rec should not be called when VAD stream succeeds")

        traces = []
        with patch.object(sd, "query_devices", return_value={"name": "Test Mic", "default_samplerate": native_rate, "max_input_channels": 1}), \
             patch.object(sd, "rec", fake_rec), \
             patch.object(sd, "InputStream", return_value=SilentStream()), \
             patch.object(speech, "trace", side_effect=lambda *a, **kw: traces.append((a, kw))):
            audio = speech._record_audio(6, use_vad=True)

        recorded_sec = audio.size / float(native_rate)
        self.assertGreaterEqual(recorded_sec, 3.2)
        self.assertLess(recorded_sec, 3.5)
        recorded_traces = [kw for a, kw in traces if len(a) >= 2 and a[1] == "mic_recorded"]
        self.assertEqual(len(recorded_traces), 1)
        self.assertEqual(recorded_traces[0]["meta"]["stopped_reason"], "no_speech_timeout")

    def test_vad_stream_failure_falls_back_to_sd_rec(self):
        native_rate = 16000
        rec_called = []

        def fake_rec(frames, **kwargs):
            rec_called.append((frames, kwargs))
            return np.full(frames, 4096, dtype=np.int16)

        with patch.object(sd, "query_devices", return_value={"name": "Test Mic", "default_samplerate": native_rate, "max_input_channels": 1}), \
             patch.object(sd, "rec", fake_rec), \
             patch.object(sd, "InputStream", side_effect=RuntimeError("stream init failed")):
            audio = speech._record_audio(2, use_vad=True)

        self.assertEqual(len(rec_called), 1)
        self.assertEqual(audio.shape, (2 * native_rate,))

    def test_gemini_audio_transcription_fast_path(self):
        audio = np.linspace(-0.4, 0.4, 16000, dtype=np.float32)
        secret_key = "AIzaSyTestSecretKeyNeverLeak1234567890"
        fake_client = Mock()
        fake_client.models.generate_content.return_value = Mock(text="  notepad kholo  ")
        traces = []

        with patch.object(config, "GROQ_API_KEY", ""), \
             patch.object(config, "GEMINI_API_KEY", secret_key), \
             patch.object(config, "GEMINI_MODEL", "gemini-2.5-flash"), \
             patch.object(speech, "_get_gemini_client", return_value=fake_client) as client_mock, \
             patch.object(speech, "trace", side_effect=lambda *a, **kw: traces.append((a, kw))):
            transcript = speech._transcribe_audio(audio)

        self.assertEqual(transcript, "notepad kholo")
        client_mock.assert_called_once_with(secret_key)
        fake_client.models.generate_content.assert_called_once()
        call_kwargs = fake_client.models.generate_content.call_args.kwargs
        self.assertEqual(call_kwargs["model"], "gemini-2.5-flash")
        contents = call_kwargs["contents"]
        self.assertEqual(len(contents), 2)
        audio_part = contents[0]
        self.assertEqual(audio_part.inline_data.mime_type, "audio/wav")
        with wave.open(io.BytesIO(audio_part.inline_data.data), "rb") as wf:
            self.assertEqual((wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes()), (1, 2, 16000, 16000))

        transcribed = [(a, kw) for a, kw in traces if len(a) >= 2 and a[1] == "transcribed"]
        self.assertEqual(len(transcribed), 1)
        self.assertIn("Gemini audio (gemini-2.5-flash)", transcribed[0][0][2])
        self.assertIn("latency_ms", transcribed[0][1]["meta"])
        for a, kw in traces:
            self.assertNotIn(secret_key, str(a) + str(kw))

    def test_gemini_audio_failure_falls_back_to_local_whisper_worker(self):
        audio = np.full(8000, 0.2, dtype=np.float32)
        fake_proc = Mock(returncode=0, stdout=json.dumps({"text": "local fallback"}).encode("utf-8"), stderr=b"")

        with patch.object(config, "GROQ_API_KEY", ""), \
             patch.object(config, "GEMINI_API_KEY", "AIza_test_key"), \
             patch.object(config, "GEMINI_MODEL", "gemini-2.5-flash"), \
             patch.object(speech, "_get_gemini_client", side_effect=RuntimeError("503 unavailable")), \
             patch.object(speech.subprocess, "run", return_value=fake_proc) as run_mock:
            transcript = speech._transcribe_audio(audio)

        self.assertEqual(transcript, "local fallback")
        run_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
