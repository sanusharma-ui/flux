"""Check prompt wiring offline, without sending user text to providers."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from backend.ai.live_session import GeminiLiveSession
from backend.ai.nvidia_vision import NvidiaChatService
from backend.ai.router import ROUTER_SYSTEM_PROMPT
from backend.ai.vision_engine import build_vision_system_instruction
from backend.personality import CHAT_SYSTEM_PROMPT, FLUX_PERSONALITY
from backend.services.agent import FluxAgent
from backend.services.groq_service import GroqService


class PersonalityTests(TestCase):
    def test_default_chat_and_internal_routing(self):
        self.assertEqual(GroqService.DEFAULT_SYSTEM, CHAT_SYSTEM_PROMPT)
        self.assertEqual(NvidiaChatService.DEFAULT_SYSTEM, CHAT_SYSTEM_PROMPT)
        self.assertIn(FLUX_PERSONALITY, CHAT_SYSTEM_PROMPT)
        self.assertNotIn("Captain", ROUTER_SYSTEM_PROMPT)

    def test_gemini_override_stays_separate(self):
        agent = FluxAgent.__new__(FluxAgent)
        agent.vision = Mock(api_key="test", model="test")
        generate = agent.vision._get_client.return_value.models.generate_content
        generate.return_value = SimpleNamespace(text="hello")
        agent._ask_gemini_text("hello")
        self.assertEqual(generate.call_args.kwargs["config"].system_instruction, CHAT_SYSTEM_PROMPT)
        agent._ask_gemini_text("classify", system_prompt=ROUTER_SYSTEM_PROMPT)
        self.assertEqual(generate.call_args.kwargs["config"].system_instruction, ROUTER_SYSTEM_PROMPT)

    def test_live_and_vision_keep_task_rules(self):
        session = GeminiLiveSession.__new__(GeminiLiveSession)
        session.safety = SimpleNamespace(confirm_sensitive=True)
        for prompt in (session._build_system_instruction(), build_vision_system_instruction(True)):
            self.assertIn(FLUX_PERSONALITY, prompt)
            self.assertIn("Captain", prompt)
            self.assertNotIn("Sanu", prompt)
            self.assertIn("click_id", prompt)
            self.assertNotIn("{safety_rule}", prompt)
