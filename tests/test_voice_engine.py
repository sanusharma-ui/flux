"""Tests for standalone voiceEngine: Voice+Chat sync, zero-hardcode SemanticIntentParser, and 3-tier STT fallback."""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

from backend import config
from backend.ai.router import HybridRouter
from backend.voiceEngine import SemanticIntentParser, UserIntent, stt


def test_voice_and_chat_produce_identical_semantic_intent():
    llm = MagicMock(
        return_value=json.dumps({
            "mode": "pc_control",
            "domain": "browser",
            "action_kind": "navigate",
            "target_concept": "history",
            "value": "",
            "language": "hinglish",
        })
    )
    parser = SemanticIntentParser(llm_ask=llm)

    voice_intent = parser.parse("  yaar mere pichle wale page pe le chal  ", source="voice")
    chat_intent = parser.parse("yaar mere pichle wale page pe le chal", source="chat")

    assert isinstance(voice_intent, UserIntent)
    assert voice_intent.mode == chat_intent.mode == "pc_control"
    assert voice_intent.domain == chat_intent.domain == "browser"
    assert voice_intent.action_kind == chat_intent.action_kind == "navigate"
    assert voice_intent.target_concept == chat_intent.target_concept == "history"
    assert voice_intent.source == "voice"
    assert chat_intent.source == "chat"
    assert "domain=browser" in voice_intent.to_prompt_hint()


def test_semantic_intent_supports_future_windows_setting_domain():
    llm = MagicMock(
        return_value=json.dumps({
            "mode": "pc_control",
            "domain": "windows_setting",
            "action_kind": "toggle",
            "target_concept": "bluetooth",
            "value": "off",
            "language": "hinglish",
        })
    )
    parser = SemanticIntentParser(llm_ask=llm)
    intent = parser.parse("bluetooth band kar de bhai", source="voice")
    assert intent.domain == "windows_setting"
    assert intent.action_kind == "toggle"
    assert intent.target_concept == "bluetooth"
    assert intent.value == "off"


def test_hybrid_router_classify_intent_syncs_with_groq():
    groq = MagicMock()
    groq.api_key = "gsk_test"
    groq.ask.return_value = json.dumps({
        "mode": "chat",
        "domain": "chat",
        "action_kind": "chat",
        "target_concept": "",
        "value": "",
        "language": "en",
    })
    router = HybridRouter(groq)
    intent = router.classify_intent("Explain TCP vs UDP", source="chat", has_vision=True, has_groq=True)
    assert intent.mode == "chat"
    assert intent.domain == "chat"
    assert intent.used_llm is True


def test_stt_falls_back_groq_to_gemini_before_local_whisper():
    audio = np.linspace(-0.3, 0.3, 16000, dtype=np.float32)
    with patch.object(config, "GROQ_API_KEY", "gsk_test"), \
         patch.object(config, "WHISPER_MODEL", "whisper-large-v3"), \
         patch.object(config, "GEMINI_API_KEY", "AIza_test"), \
         patch.object(stt, "_transcribe_via_groq", side_effect=RuntimeError("groq timeout")), \
         patch.object(stt, "_transcribe_via_gemini", return_value="open settings") as gem_mock, \
         patch.object(stt.subprocess, "run") as local_mock:
        text = stt._transcribe_audio(audio)
    assert text == "open settings"
    gem_mock.assert_called_once()
    local_mock.assert_not_called()


def test_voice_engine_has_no_coupling_to_os_control_or_browser_engine():
    pkg_dir = Path(__file__).resolve().parents[1] / "backend" / "voiceEngine"
    for py_file in pkg_dir.glob("*.py"):
        src = py_file.read_text(encoding="utf-8")
        assert "backend.os_control" not in src
        assert "backend.browser_engine" not in src
        assert "backend.ai" not in src
