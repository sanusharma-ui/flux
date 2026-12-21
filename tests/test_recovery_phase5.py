"""Phase 5 regression and acceptance tests: bounded task state, recovery by cause, failover, Stop generation, and input ownership."""

import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import ANY, MagicMock, patch

from PIL import Image

from backend.ai.gemini_vision import GeminiVisionAgent
from backend.ai.nvidia_vision import NvidiaChatService, NvidiaVisionAgent
from backend.ai.router import HybridRouter
from backend.ai.vision_engine import VisionControlEngine
from backend.control import TaskState
from backend.knowledge import EpisodicMemory
from backend.os_control import (
    AbortRequested,
    OSExecutor,
    SafetyGuard,
    ScreenCapture,
    ScreenGrounder,
    UIAutomationInspector,
    WindowsController,
)
from backend.runtime import Runtime
from backend.services.agent import FluxAgent
from backend.services.groq_service import GroqService


def _fake_screen() -> ScreenCapture:
    return ScreenCapture(
        max_edge=640,
        jpeg_quality=60,
        grabber=lambda: Image.new("RGB", (1920, 1080), (20, 22, 26)),
    )


class Phase5RecoveryAndOwnershipTests(unittest.TestCase):
    def test_provider_timeout_after_submit_carries_ledger_and_prevents_second_submission(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = MagicMock(spec=WindowsController)
        ctrl.safety = safety
        ctrl.get_active_window.return_value = {
            "title": "Signup - Google Chrome",
            "hwnd": 88,
            "bounds": (0, 0, 1920, 1080),
            "display": (1920, 1080),
        }
        ctrl.list_windows.return_value = [{"title": "Signup - Google Chrome", "hwnd": 88}]
        inspector = UIAutomationInspector(element_provider=lambda _t: [], focused_provider=lambda _t: None)
        executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector)

        submissions = {"count": 0}
        stamp = ("ws://127.0.0.1/page/1", ("f1", "l1", "http://127.0.0.1:8000/signup"))

        def fake_browser_run(params, _snapshot, guard):
            guard()
            op = params.get("operation")
            if op == "activate":
                submissions["count"] += 1
                executor.browser.pending = stamp
                executor.browser.locked_hwnd = 88
                return {
                    "ok": True,
                    "action": "browser_control",
                    "operation": "activate",
                    "state": "pending",
                    "pending": True,
                    "confirmed": False,
                    "effect_verified": False,
                    "detail": "Browser activate: pending",
                }
            # Read-only inspect reconciles the earlier submission.
            executor.browser.pending = None
            executor.browser.completed = True
            return {
                "ok": True,
                "action": "browser_control",
                "operation": "inspect",
                "state": "success",
                "pending": False,
                "confirmed": True,
                "controls": [],
                "gaps": [],
                "truncated": False,
                "effect_verified": False,
                "detail": "Browser inspect: success (approved account confirmed)",
            }

        # Provider 1 (Gemini) submits on step 1, then times out (504) on step 2 before knowing the outcome.
        gem_calls = {"i": 0}

        def gemini_generate(**_kwargs):
            gem_calls["i"] += 1
            if gem_calls["i"] == 1:
                return SimpleNamespace(
                    function_calls=[SimpleNamespace(name="browser_control", args={"operation": "activate", "ref": "r1"})],
                    text="",
                )
            raise RuntimeError("504 DEADLINE_EXCEEDED provider timeout after submit")

        gem_client = MagicMock()
        gem_client.models.generate_content.side_effect = gemini_generate
        gemini = GeminiVisionAgent(
            os_executor=executor,
            screen=_fake_screen(),
            safety=safety,
            api_key="AIza_test",
            model="gemini-3.1-flash-lite",
            client_factory=lambda _k: gem_client,
        )
        gemini._settle_delay = lambda _t: 0.0

        # Provider 2 (NVIDIA) erroneously tries to click/activate again first, which MUST be blocked by
        # unresolved-submission reconciliation, then inspects status and reports truthfully.
        nv_prompts = []
        nv_responses = [
            {
                "choices": [{
                    "message": {
                        "content": "",
                        "tool_calls": [{
                            "id": "c1",
                            "type": "function",
                            "function": {
                                "name": "click",
                                "arguments": '{"x": 500, "y": 600}',
                            },
                        }],
                    }
                }]
            },
            {
                "choices": [{
                    "message": {
                        "content": "",
                        "tool_calls": [{
                            "id": "c2",
                            "type": "function",
                            "function": {
                                "name": "browser_control",
                                "arguments": '{"operation": "inspect"}',
                            },
                        }],
                    }
                }]
            },
            {
                "choices": [{
                    "message": {"content": "Account confirmed after reconciliation."},
                }]
            },
        ]
        nv_idx = {"i": 0}

        class FakeHttpResp:
            status_code = 200

            def __init__(self, payload):
                self._payload = payload

            def raise_for_status(self):
                pass

            def json(self):
                return self._payload

        def fake_nv_post(_url, **kwargs):
            user_blocks = kwargs["json"]["messages"][1]["content"]
            nv_prompts.append(user_blocks[0]["text"])
            resp = FakeHttpResp(nv_responses[nv_idx["i"]])
            nv_idx["i"] += 1
            return resp

        nvidia = NvidiaVisionAgent(
            os_executor=executor,
            screen=_fake_screen(),
            safety=safety,
            api_key="nvapi_test",
            model="nvidia/test-vl",
            http_post=fake_nv_post,
        )
        nvidia._settle_delay = lambda _t: 0.0

        groq_mock = MagicMock(spec=GroqService, api_key="")
        flux = FluxAgent(
            groq=groq_mock,
            safety=safety,
            screen=_fake_screen(),
            os_executor=executor,
            router=HybridRouter(groq_mock, fallback_classifier=lambda _p, _s: '{"mode":"pc_control"}'),
            vision=gemini,
            nvidia_vision=nvidia,
            nvidia_chat=MagicMock(spec=NvidiaChatService, api_key="nvapi_test"),
            vision_provider="auto",
        )
        with patch.object(executor.browser, "run", side_effect=fake_browser_run), patch.object(
            executor.browser.bridge, "inspect_active_tab", return_value=("http://127.0.0.1:8000/signup", [])
        ), patch.object(executor.browser.bridge, "document_matches", return_value=True):
            executor.browser.bridge.document_stamp = stamp
            reply = flux.handle("Create an account")

        self.assertEqual(submissions["count"], 1)
        ctrl.click.assert_not_called()
        self.assertTrue(any("reconcil" in p.lower() for p in nv_prompts))
        self.assertIn("confirmed", reply.lower())
        self.assertIsNotNone(flux.last_task_state)
        self.assertEqual(flux.last_task_state.state, "verified")
        self.assertEqual(len(flux.last_task_state.outstanding_actions), 0)

    def test_late_model_response_after_stop_and_resume_emits_zero_late_input(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = MagicMock(spec=WindowsController)
        ctrl.safety = safety
        ctrl.get_active_window.return_value = {
            "title": "Notepad",
            "hwnd": 12,
            "bounds": (0, 0, 1920, 1080),
            "display": (1920, 1080),
        }
        ctrl.list_windows.return_value = [{"title": "Notepad", "hwnd": 12}]
        inspector = UIAutomationInspector(
            element_provider=lambda _t: [{"name": "Save", "control_type": "Button", "x": 300, "y": 200, "width": 80, "height": 32}],
            focused_provider=lambda _t: None,
            point_provider=lambda _x, _y: [{"name": "Save", "control_type": "Button", "help": "", "automation_id": ""}],
        )
        executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector)

        in_model_call = threading.Event()
        release_late_response = threading.Event()

        def slow_model_call(_jpeg, _prompt, _extra):
            in_model_call.set()
            release_late_response.wait(3.0)
            return ([("click_id", {"id": 1})], "")

        engine = VisionControlEngine(
            provider_name="SlowProvider",
            model_name="slow-vlm",
            os_executor=executor,
            screen=_fake_screen(),
            safety=safety,
            call_model=slow_model_call,
            extract_calls_and_text=lambda r: r,
            format_error=lambda e: (str(e), False),
            settle_delay=lambda _t: 0.0,
            grounder=ScreenGrounder(inspector),
            memory=EpisodicMemory(enabled=False),
        )

        outcome_holder = {}

        def worker():
            gen = safety.acquire_lease("desktop")
            try:
                with safety.bind_task(gen, owner="desktop"):
                    outcome_holder["result"] = engine.run("Click Save", task_state=TaskState.start("Click Save", owner="desktop", generation=gen))
            except AbortRequested as exc:
                outcome_holder["aborted"] = str(exc)
            except Exception as exc:
                outcome_holder["error"] = repr(exc)
            finally:
                safety.release_lease("desktop", gen)

        t = threading.Thread(target=worker)
        t.start()
        self.assertTrue(in_model_call.wait(5.0), f"Worker did not reach model call: {outcome_holder}")

        # User presses Stop, then immediately presses Resume BEFORE the slow model HTTP call returns!
        safety.abort("FLUX halted by emergency stop.")
        safety.reset()
        release_late_response.set()
        t.join(timeout=3.0)

        self.assertIn("aborted", outcome_holder)
        ctrl.click.assert_not_called()

    def test_remote_telegram_command_rejected_while_live_owns_input(self):
        from PyQt5.QtWidgets import QApplication

        _app = QApplication.instance() or QApplication([])
        emitted = []
        with patch("backend.config.TELEGRAM_ENABLED", False), patch("backend.config.WAKE_WORD_ENABLED", False):
            rt = Runtime(emitted.append)

        fake_live = MagicMock()
        fake_live.is_active = True
        fake_live.start.return_value = True
        rt._create_live_session = lambda: fake_live
        rt.telegram = MagicMock()
        rt.telegram.stopped.is_set.return_value = False

        rt.start_live()
        self.assertTrue(rt.live_active)
        self.assertEqual(rt.safety.current_owner, "live")

        remote_task = MagicMock()
        remote_task.cancelled.is_set.return_value = False
        remote_task.kind = "command"
        remote_task.text = "open notepad"
        remote_task.user_id = 12345

        with patch.object(rt.agent, "handle") as handle_spy:
            rt.remote(remote_task)
            handle_spy.assert_not_called()

        remote_task.finish.assert_called_once()
        finish_msg = remote_task.finish.call_args[0][0]
        self.assertIn("live", finish_msg.lower())
        rt.stop_live()
        self.assertIsNone(rt.safety.current_owner)

    def test_recovers_missing_target_by_switching_to_ocr_without_user_prompt(self):
        safety = SafetyGuard(mouse_takeover_enabled=False)
        ctrl = MagicMock(spec=WindowsController)
        ctrl.safety = safety
        ctrl.get_active_window.return_value = {
            "title": "Installer",
            "hwnd": 501,
            "bounds": (0, 0, 1920, 1080),
            "display": (1920, 1080),
        }
        ctrl.list_windows.return_value = [{"title": "Installer", "hwnd": 501}]
        ctrl.click.return_value = (640, 720)

        # UIA has >= 9 unrelated controls so OCR is NOT run on step 1 by default.
        uia_controls = [
            {"name": f"Sidebar Item {i}", "control_type": "ListItem", "x": 100, "y": 80 + i * 50, "width": 140, "height": 34}
            for i in range(1, 11)
        ]
        ocr_grounder = MagicMock()
        ocr_grounder.scan_image.return_value = [
            {"name": "Continue", "control_type": "Text (OCR)", "x": 640, "y": 720, "width": 120, "height": 38, "source": "ocr"}
        ]
        ocr_grounder.scan_region.return_value = ocr_grounder.scan_image.return_value

        inspector = UIAutomationInspector(
            element_provider=lambda _t: list(uia_controls),
            focused_provider=lambda _t: None,
            point_provider=lambda nx, ny: (
                [{"name": "Pane", "control_type": "Pane", "help": "", "automation_id": ""}]
                if (int(nx), int(ny)) == (640, 720)
                else []
            ),
        )
        executor = OSExecutor(controller=ctrl, safety=safety, ui_inspector=inspector, ocr_grounder=ocr_grounder)
        grounder = ScreenGrounder(inspector, ocr_grounder=ocr_grounder)

        # Step 1: click_id(99) fails with missing target -> recovery switches observation to force_ocr=True on Step 2!
        # Step 2: OCR badge for "Continue" is now present in snapshot; model clicks that badge id and succeeds without asking user.
        seen_prompts = []
        step_counter = {"n": 0}

        def fake_model(_jpeg, prompt, _extra):
            seen_prompts.append(prompt)
            step_counter["n"] += 1
            if step_counter["n"] == 1:
                return ([("click_id", {"id": 99})], "")
            if step_counter["n"] == 2:
                # Find the badge id assigned to "Continue" in the OCR-enriched prompt
                for el in executor.grounding.elements:
                    if el.name == "Continue":
                        return ([("click_id", {"id": el.id})], "")
                self.fail("Expected OCR recovery to surface 'Continue' badge on step 2")
            return ([], "Clicked Continue.")

        state = TaskState.start("Click Continue", owner="desktop", generation=1)
        engine = VisionControlEngine(
            provider_name="TestVision",
            model_name="test-vlm",
            os_executor=executor,
            screen=_fake_screen(),
            safety=safety,
            call_model=fake_model,
            extract_calls_and_text=lambda r: r,
            format_error=lambda e: (str(e), False),
            settle_delay=lambda _t: 0.0,
            grounder=grounder,
            memory=EpisodicMemory(enabled=False),
        )
        outcome = engine.run("Click Continue", task_state=state)
        self.assertFalse(outcome.needs_followup)
        self.assertGreaterEqual(ocr_grounder.scan_image.call_count, 1)
        ctrl.click.assert_called_once()
        self.assertTrue(any("Continue" in p for p in seen_prompts[1:]))

    def test_two_identical_failures_on_unchanged_evidence_disable_replanning_and_scrub_secrets(self):
        state = TaskState.start(
            "Login with AIzaSySecretKey1234567890 and test@example.com",
            owner="desktop",
            generation=1,
        )
        self.assertNotIn("AIzaSySecretKey1234567890", state.goal_summary)
        self.assertNotIn("test@example.com", state.goal_summary)

        obs_sig = ("WindowA", 101, 3, "")
        c1 = state.record_failure(tool="click_id", target="id=2", error="Element missing", obs_sig=obs_sig)
        self.assertEqual(c1, "missing_target")
        self.assertTrue(state.replanning_enabled)

        c2 = state.record_failure(tool="click_id", target="id=2", error="Element missing", obs_sig=obs_sig)
        self.assertEqual(c2, "repeated_failure")
        self.assertTrue(state.is_strategy_blocked("click_id", "id=2", obs_sig))
        self.assertFalse(state.replanning_enabled)


if __name__ == "__main__":
    unittest.main()
