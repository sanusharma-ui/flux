import io
import json
import threading
import unittest
import wave
from unittest.mock import Mock, patch

import numpy as np
import sounddevice as sd

from backend import config
from backend.services import speech_recognition as speech
from backend.services import whisper_worker


class SpeechRecognitionTests(unittest.TestCase):
    def setUp(self):
        self.device = type("AudioDefaults", (), {"device": (1, 4)})()
        self.audio = np.full(6 * 44100, 4096, dtype=np.int16)
        self.record_patch = patch.object(sd, "rec", return_value=self.audio)
        self.patches = [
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


if __name__ == "__main__":
    unittest.main()
