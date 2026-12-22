"""Unit tests for Phase 3 Hybrid Router, Gemini Vision PC-Control loop, and FluxAgent."""

from types import SimpleNamespace
import unittest
from unittest.mock import ANY, MagicMock

from PIL import Image

from backend.ai.gemini_vision import GeminiVisionAgent
from backend.ai.nvidia_vision import NvidiaChatService, NvidiaVisionAgent
from backend.ai.router import HybridRouter
from backend.os_control import OSExecutor, SafetyGuard, ScreenCapture, WindowsController
from backend.services.agent import FluxAgent
from backend.services.groq_service import GroqService


def _fake_screen() -> ScreenCapture:
    return ScreenCapture(
        max_edge=640,
        jpeg_quality=60,
        grabber=lambda: Image.new("RGB", (1920, 1080), (18, 18, 22)),
    )


def _mock_controller(safety: SafetyGuard) -> MagicMock:
    ctrl = MagicMock(spec=WindowsController)
    ctrl.safety = safety
    ctrl.open_app.return_value = "WhatsApp"
    ctrl.click.return_value = (400, 220)
    ctrl.type_text.return_value = 5
    ctrl.get_active_window.return_value = {"title": "WhatsApp", "hwnd": 1}
    ctrl.list_windows.return_value = [{"title": "WhatsApp", "hwnd": 1}]
    ctrl.wait.return_value = 0.05
    return ctrl


class HybridRouterTests(unittest.TestCase):
    def test_routes_chat_to_groq_and_pc_tasks_to_gemini(self):
        groq = MagicMock(spec=GroqService)
        groq.api_key = "gsk_test"
        groq.ask.side_effect = ['{"mode":"chat"}', '{"mode":"pc_control"}']
        router = HybridRouter(groq)

        self.assertEqual(
            router.classify("Quantum physics kya hai?", has_gemini=True, has_groq=True),
            "chat",
        )
        self.assertEqual(
            router.classify("WhatsApp khol kar Rahul ko hello bhejo", has_gemini=True, has_groq=True),
            "pc_control",
        )

    def test_pending_followup_skips_router_and_routes_to_pc_control(self):
        groq = MagicMock(spec=GroqService)
        groq.api_key = "gsk_test"
        router = HybridRouter(groq)
        self.assertEqual(
            router.classify("haan bhej do", has_gemini=True, has_groq=True, has_pending_task=True),
            "pc_control",
        )
        groq.ask.assert_not_called()

    def test_fallbacks_when_one_provider_missing(self):
        groq = MagicMock(spec=GroqService)
        router = HybridRouter(groq)
        self.assertEqual(router.classify("open chrome", has_gemini=False, has_groq=True), "chat")
        self.assertEqual(router.classify("hello", has_gemini=True, has_groq=False), "chat")
        self.assertEqual(router.classify("open notepad", has_gemini=True, has_groq=False), "pc_control")

    def test_fast_path_pc_control_skips_router_llm(self):
        groq = MagicMock(spec=GroqService)
        groq.api_key = "gsk_test"
        fallback = MagicMock(return_value='{"mode":"chat"}')
        router = HybridRouter(groq, fallback_classifier=fallback)

        obvious_pc_commands = [
            "open notepad",
            "please launch chrome",
            "WhatsApp khol do",
            "YouTube chalao",
            "Notepad band karo",
            "scroll down",
            "click on settings",
            "mere screen par kya hai?",
            "what's on my screen",
            "take a screenshot",
        ]
        for cmd in obvious_pc_commands:
            with self.subTest(cmd=cmd):
                self.assertEqual(
                    router.classify(cmd, has_gemini=True, has_groq=True),
                    "pc_control",
                )
        groq.ask.assert_not_called()
        fallback.assert_not_called()

    def test_general_questions_do_not_false_positive_pc_fast_path(self):
        groq = MagicMock(spec=GroqService)
        groq.api_key = "gsk_test"
        groq.ask.return_value = '{"mode":"chat"}'
        router = HybridRouter(groq)

        general_questions = [
            "What is a browser tab?",
            "What is open source on GitHub?",
            "How does YouTube search work?",
            "What is the best word to start an essay?",
            "Explain what a browser window is",
            "Quantum physics kya hai?",
        ]
        for q in general_questions:
            with self.subTest(question=q):
                self.assertEqual(
                    router.classify(q, has_gemini=True, has_groq=True),
                    "chat",
                )
        self.assertEqual(groq.ask.call_count, len(general_questions))

    def test_vision_batching_settle_delays_and_persistent_sessions(self):
        import requests

        self.assertEqual(GeminiVisionAgent.MAX_CALLS_PER_STEP, 5)
        self.assertEqual(NvidiaVisionAgent.MAX_CALLS_PER_STEP, 5)
        for cls in (GeminiVisionAgent, NvidiaVisionAgent):
            self.assertAlmostEqual(cls._settle_delay("open_app"), 0.65)
            self.assertAlmostEqual(cls._settle_delay("focus_window"), 0.22)
            self.assertAlmostEqual(cls._settle_delay("click"), 0.16)
            self.assertAlmostEqual(cls._settle_delay("click_element"), 0.16)
            self.assertAlmostEqual(cls._settle_delay("type_text"), 0.10)

        self.assertIsInstance(GroqService(api_key="gsk_test")._session, requests.Session)
        self.assertIsInstance(NvidiaChatService(api_key="nvapi_test")._session, requests.Session)

        safety = SafetyGuard(mouse_takeover_enabled=False)
        executor = OSExecutor(controller=_mock_controller(safety), safety=safety)
        nv_default = NvidiaVisionAgent(os_executor=executor, screen=_fake_screen(), safety=safety, api_key="nvapi_test")
        self.assertIsInstance(nv_default._session, requests.Session)
        self.assertEqual(nv_default._http_post, nv_default._session.post)


class GeminiVisionAgentTests(unittest.TestCase):
    def test_failed_click_stops_dependent_typing(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        executor = MagicMock()
        executor.controller.get_active_window.return_value = {"title": "App"}
        executor.controller.list_windows.return_value = []
        executor.execute.return_value = {"ok": False, "error": "ambiguous target"}
        client = MagicMock()
        client.models.generate_content.side_effect = [
            SimpleNamespace(function_calls=[
                SimpleNamespace(name="click_element", args={"query": "Search"}),
                SimpleNamespace(name="type_text", args={"text": "hello"}),
            ], text=""),
            SimpleNamespace(function_calls=[], text="Could not identify the target."),
        ]
        agent = GeminiVisionAgent(os_executor=executor, screen=_fake_screen(), safety=safety,
                                  api_key="test", client_factory=lambda _key: client)
        agent.run("Search for hello")
        executor.execute.assert_called_once_with("click_element", {"query": "Search"})

    def test_multistep_observe_act_verify_loop_and_action_points(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = _mock_controller(safety)
        points = []
        steps = []
        executor = OSExecutor(controller=ctrl, safety=safety, on_action_point=lambda x, y, t: points.append((x, y, t)))
        executor.ui_inspector._element_provider = lambda _: []
        executor.ui_inspector._focused_provider = lambda _: dict(
            name="Search", control_type="Edit", x=210, y=150, editable=True, is_password=False)

        responses = [
            SimpleNamespace(
                function_calls=[SimpleNamespace(name="open_app", args={"name": "WhatsApp"})],
                text="",
            ),
            SimpleNamespace(
                function_calls=[
                    SimpleNamespace(name="click", args={"x": 210, "y": 150}),
                    SimpleNamespace(name="type_text", args={"text": "Rahul", "press_enter": True}),
                ],
                text="",
            ),
            SimpleNamespace(
                function_calls=[],
                text="WhatsApp khol kar Rahul ki chat open kar di hai.",
            ),
        ]
        call_idx = {"i": 0}

        fake_client = MagicMock()

        def fake_generate_content(**_kwargs):
            resp = responses[call_idx["i"]]
            call_idx["i"] += 1
            return resp

        fake_client.models.generate_content.side_effect = fake_generate_content

        screen = _fake_screen()
        draw_grid_calls = []
        orig_capture = screen.capture

        def spy_capture(*args, **kwargs):
            draw_grid_calls.append(kwargs.get("draw_grid"))
            return orig_capture(*args, **kwargs)

        screen.capture = spy_capture

        agent = GeminiVisionAgent(
            os_executor=executor,
            screen=screen,
            safety=safety,
            api_key="AIza_test",
            model="gemini-3.8-flash",
            on_step=steps.append,
            client_factory=lambda _key: fake_client,
        )
        # Skip real settle sleeps in unit test
        agent._settle_delay = lambda _tool: 0.0

        outcome = agent.run("WhatsApp me Rahul ki chat kholo")
        self.assertFalse(outcome.needs_followup)
        self.assertEqual(outcome.status, "unknown")
        self.assertNotIn("open kar di", outcome.reply)
        self.assertEqual(outcome.steps_taken, 2)
        self.assertTrue(draw_grid_calls)
        self.assertTrue(all(flag is True for flag in draw_grid_calls))
        sys_prompt = agent._build_system_instruction()
        self.assertIn("click_element", sys_prompt)
        self.assertIn("find_ui_elements", sys_prompt)
        self.assertIn("100", sys_prompt)
        self.assertIn("Hinglish", sys_prompt)
        ctrl.open_app.assert_called_once_with("WhatsApp")
        ctrl.click.assert_called_once_with(210, 150, button="left", clicks=1, before_press=ANY)
        ctrl.type_text.assert_called_once_with("Rahul", before_input=executor._check_input)
        ctrl.press_key.assert_called_once_with("enter")
        self.assertEqual(points, [(210.0, 150.0, "click")])
        self.assertEqual(len(steps), 3)

    def test_ask_user_followup_and_cancel_in_flux_agent(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = _mock_controller(safety)
        executor = OSExecutor(controller=ctrl, safety=safety)

        groq = MagicMock(spec=GroqService)
        groq.api_key = "gsk_test"
        groq.ask.return_value = '{"mode":"pc_control"}'

        fake_client = MagicMock()
        fake_client.models.generate_content.side_effect = [
            SimpleNamespace(
                function_calls=[SimpleNamespace(name="ask_user", args={"question": "Kya main Rahul ko 'Happy Birthday' bhej du?"})],
                text="",
            ),
            SimpleNamespace(
                function_calls=[SimpleNamespace(name="click", args={"x": 920, "y": 930})],
                text="",
            ),
            SimpleNamespace(
                function_calls=[],
                text="Message bhej diya!",
            ),
        ]

        vision = GeminiVisionAgent(
            os_executor=executor,
            screen=_fake_screen(),
            safety=safety,
            api_key="AIza_test",
            model="gemini-3.8-flash",
            client_factory=lambda _key: fake_client,
        )
        vision._settle_delay = lambda _tool: 0.0

        flux = FluxAgent(groq=groq, safety=safety, screen=_fake_screen(), os_executor=executor, vision=vision)

        reply1 = flux.handle("Rahul ko happy birthday bhej do")
        self.assertIn("bhej du", reply1)

        reply2 = flux.handle("haan bhej do")
        self.assertIn("unconfirmed", reply2)
        ctrl.click.assert_called_once_with(920, 930, button="left", clicks=1, before_press=ANY)

        # Now test local cancel without hitting API
        fake_client.models.generate_content.side_effect = [
            SimpleNamespace(
                function_calls=[SimpleNamespace(name="ask_user", args={"question": "Confirm delete?"})],
                text="",
            )
        ]
        flux.handle("delete temp file")
        self.assertEqual(flux.handle("mat karo"), "Cancelled.")

    def test_rate_limit_and_invalid_key_errors_are_clear(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        executor = OSExecutor(controller=_mock_controller(safety), safety=safety)

        fake_client = MagicMock()
        fake_client.models.generate_content.side_effect = RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded")
        agent = GeminiVisionAgent(
            os_executor=executor,
            screen=_fake_screen(),
            safety=safety,
            api_key="AIza_test",
            model="gemini-3.8-flash",
            client_factory=lambda _key: fake_client,
        )
        outcome = agent.run("open chrome")
        self.assertTrue(outcome.rate_limited)
        self.assertIn("quota", outcome.reply.lower())


class NvidiaVisionAndFailoverTests(unittest.TestCase):
    def test_nvidia_vision_executes_openai_tool_calls(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = _mock_controller(safety)
        points = []
        executor = OSExecutor(controller=ctrl, safety=safety, on_action_point=lambda x, y, t: points.append((x, y, t)))

        class FakeResp:
            def __init__(self, payload, status_code=200):
                self._payload = payload
                self.status_code = status_code

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

            def json(self):
                return self._payload

        responses = [
            FakeResp({
                "choices": [{
                    "message": {
                        "content": "",
                        "tool_calls": [{
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "click",
                                "arguments": '{"x": 320, "y": 480}',
                            },
                        }],
                    }
                }]
            }),
            FakeResp({
                "choices": [{
                    "message": {
                        "content": "Button par click kar diya hai!",
                    }
                }]
            }),
        ]
        idx = {"i": 0}

        def fake_post(_url, **_kwargs):
            r = responses[idx["i"]]
            idx["i"] += 1
            return r

        screen = _fake_screen()
        nv_grid_calls = []
        orig_capture = screen.capture

        def spy_capture(*args, **kwargs):
            nv_grid_calls.append(kwargs.get("draw_grid"))
            return orig_capture(*args, **kwargs)

        screen.capture = spy_capture

        nv = NvidiaVisionAgent(
            os_executor=executor,
            screen=screen,
            safety=safety,
            api_key="nvapi_test",
            model="meta/llama-4-maverick-17b-128e-instruct",
            http_post=fake_post,
        )
        nv._settle_delay = lambda _tool: 0.0

        # A named coordinate click needs a matching visible control at that point.
        submit = dict(name="Submit", control_type="Button", x=320, y=480, width=80, height=30)
        executor.ui_inspector._element_provider = lambda _: [submit]
        executor.ui_inspector._point_provider = lambda x, y: [submit]
        outcome = nv.run("Click submit")
        self.assertFalse(outcome.rate_limited)
        self.assertEqual(outcome.status, "unknown")
        self.assertNotIn("click kar diya", outcome.reply.lower())
        self.assertEqual(points, [(320.0, 480.0, "click")])
        self.assertTrue(nv_grid_calls)
        self.assertTrue(all(flag is True for flag in nv_grid_calls))

    def test_gemini_503_auto_fails_over_to_nvidia(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = _mock_controller(safety)
        executor = OSExecutor(controller=ctrl, safety=safety)

        fake_gemini_client = MagicMock()
        fake_gemini_client.models.generate_content.side_effect = RuntimeError(
            "503 UNAVAILABLE. This model is currently experiencing high demand."
        )
        gemini = GeminiVisionAgent(
            os_executor=executor,
            screen=_fake_screen(),
            safety=safety,
            api_key="AIza_test",
            model="gemini-3.8-flash",
            client_factory=lambda _k: fake_gemini_client,
        )

        class FakeResp:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return {"choices": [{"message": {"content": "NVIDIA se kaam ho gaya!"}}]}

        nvidia = NvidiaVisionAgent(
            os_executor=executor,
            screen=_fake_screen(),
            safety=safety,
            api_key="nvapi_test",
            model="meta/llama-4-maverick-17b-128e-instruct",
            http_post=lambda _u, **_kw: FakeResp(),
        )
        groq = MagicMock(spec=GroqService)
        groq.api_key = ""
        nv_chat = MagicMock(spec=NvidiaChatService)
        nv_chat.api_key = "nvapi_test"

        steps = []
        flux = FluxAgent(
            groq=groq,
            safety=safety,
            screen=_fake_screen(),
            os_executor=executor,
            vision=gemini,
            nvidia_vision=nvidia,
            nvidia_chat=nv_chat,
            vision_provider="auto",
            on_step=steps.append,
        )
        reply = flux.handle("mere screen par kya khula hai?")
        self.assertEqual(reply, "NVIDIA se kaam ho gaya!")
        self.assertTrue(any("switching to NVIDIA NIM" in s for s in steps))

    def test_desktop_screenshot_fast_path_handles_typo_without_llm(self):
        import tempfile
        from pathlib import Path
        from backend.services.agent import is_desktop_screenshot_request

        for phrase in (
            "take screenshort",
            "take screenshot",
            "please take a screenshot",
            "ek screenshot le lo",
            "screenshot",
            "ss le lo",
        ):
            self.assertTrue(is_desktop_screenshot_request(phrase), phrase)
        self.assertFalse(is_desktop_screenshot_request("open youtube and take a screenshot"))
        self.assertFalse(is_desktop_screenshot_request("what is a screenshot?"))

        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = _mock_controller(safety)
        screen = _fake_screen()
        with tempfile.TemporaryDirectory() as tmp:
            orig_save = screen.save_screenshot
            screen.save_screenshot = lambda filename=None, directory=None: orig_save(  # type: ignore[method-assign]
                filename=filename,
                directory=tmp,
            )
            executor = OSExecutor(controller=ctrl, safety=safety, screen=screen)
            groq = MagicMock(spec=GroqService)
            groq.api_key = ""
            vision = MagicMock(spec=GeminiVisionAgent)
            vision.api_key = ""
            nv_vision = MagicMock(spec=NvidiaVisionAgent)
            nv_vision.api_key = ""
            nv_chat = MagicMock(spec=NvidiaChatService)
            nv_chat.api_key = ""

            flux = FluxAgent(
                groq=groq,
                safety=safety,
                screen=screen,
                os_executor=executor,
                vision=vision,
                nvidia_vision=nv_vision,
                nvidia_chat=nv_chat,
            )
            reply = flux.handle("take screenshort")
            self.assertIn("Screenshot saved to", reply)
            self.assertIn("1920x1080", reply)
            saved_files = list(Path(tmp).glob("*.png"))
            self.assertEqual(len(saved_files), 1)
            vision.run.assert_not_called()
            nv_vision.run.assert_not_called()

    def test_gemini_extract_calls_and_text_ignores_thought_parts_without_accessing_text_prop(self):
        class StrictResponse:
            function_calls = [SimpleNamespace(name="take_screenshot", args={})]
            candidates = [
                SimpleNamespace(
                    content=SimpleNamespace(
                        parts=[
                            SimpleNamespace(thought=True, text="internal reasoning"),
                            SimpleNamespace(thought=False, text="Done!"),
                        ]
                    )
                )
            ]

            @property
            def text(self):
                raise AssertionError("response.text should not be accessed when candidates are present")

        calls, text = GeminiVisionAgent._extract_calls_and_text(StrictResponse())
        self.assertEqual(calls, [("take_screenshot", {})])
        self.assertEqual(text, "Done!")


if __name__ == "__main__":
    unittest.main()
