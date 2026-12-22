"""Opt-in real Gemini Live + Chrome check. Only the disposable page is shared."""
import asyncio
import io
import time
from uuid import uuid4

from manual_chrome_input import TestWindow
from google.genai import types
from PIL import Image
from playwright.async_api import async_playwright
from win32com.client import Dispatch

from backend.ai.live_session import GeminiLiveSession, _level_live_audio
from backend.os_control.executor import OSExecutor
from backend.os_control.screen import ScreenCapture


def spoken_command():
    stream = Dispatch("SAPI.SpMemoryStream")
    stream.Format.Type = 18  # SAFT16kHz16BitMono
    voice = Dispatch("SAPI.SpVoice")
    voice.AudioOutputStream = stream
    voice.Speak("Search for Saturn in the catalog search box and press enter.")
    return bytes(stream.GetData()) + bytes(32000)


class PageOnly(OSExecutor):
    def execute(self, name, args):
        self.controller.check_window()
        if name == "type_into_id" and self.grounding:
            field = self.grounding.get(args.get("id"))
            if field and field.name == "Catalog search" and str(args.get("text", "")).lower() == "saturn":
                return super().execute(name, args)
        if name == "find_ui_elements":
            return super().execute(name, args)
        return {"ok": False, "error": "Use type_into_id on Catalog search with press_enter."}


async def main():
    audio = spoken_command()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", headless=False,
            args=["--force-renderer-accessibility", "--start-maximized"])
        page = await browser.new_page(no_viewport=True)
        title = "FLUX search " + uuid4().hex[:10]
        await page.set_content(f"""<title>{title}</title>
        <style>body{{padding:130px}}input{{width:280px;height:48px}}input:focus{{width:420px}}</style>
        <h1>Catalog</h1><form onsubmit="event.preventDefault();document.querySelector('output').textContent=this.q.value">
        <input name="q" aria-label="Catalog search" placeholder="Catalog search"><output></output></form>""")
        await page.bring_to_front()
        await asyncio.sleep(.5)
        ctrl = TestWindow()
        active = ctrl.get_active_window()
        if title not in active["title"]:
            raise RuntimeError("Chrome test window not active")
        ctrl.hwnd = active["hwnd"]
        exe = PageOnly(controller=ctrl)
        image = Image.new("RGB", ctrl.get_screen_size(), "white")
        async def refresh():
            ctrl.check_window()
            shot = Image.open(io.BytesIO(await page.screenshot()))
            image.paste(shot, (0, image.height - shot.height))
        await refresh()
        live = GeminiLiveSession(exe, exe.safety, screen=ScreenCapture(grabber=image.copy), audio_enabled=False)
        live._grounder.timeout_s = 1.5
        config = live._build_live_config()
        config.tools[0].function_declarations = [d for d in config.tools[0].function_declarations
                                                if d.name in {"type_into_id", "find_ui_elements"}]
        async with live._get_client().aio.live.connect(model=live.model, config=config) as session:
            frame, snap = await live._capture_screen_frame()
            field = next(el for el in snap.elements if el.name == "Catalog search")
            await live._publish_frame(session, frame, snap)
            print("Connected, catalog field", field.id, flush=True)
            for i in range(0, len(audio), 3200):
                await live._send_realtime(session, audio=types.Blob(
                    data=_level_live_audio(audio[i:i+3200]), mime_type="audio/pcm;rate=16000"))
                await asyncio.sleep(.1)
            await live._send_audio_stream_end(session)
            async with asyncio.timeout(25):
                for _ in range(4):
                    async for msg in session.receive():
                        content = msg.server_content
                        if content and content.input_transcription:
                            live._input_transcript_buf.append(content.input_transcription.text or "")
                        if msg.tool_call:
                            live._flush_input_transcript()
                            calls = msg.tool_call.function_calls
                            print("Live tools", [c.name for c in calls], flush=True)
                            await refresh()
                            await live._execute_tool_calls_locked(session, calls)
                            value = await page.locator("output").text_content()
                            if value.casefold() == "saturn":
                                print("Verified submitted value: Saturn")
                                return
        raise RuntimeError("Live did not complete the test form")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        print("Live test failed:", type(exc).__name__, getattr(exc, "code", ""))
        raise SystemExit(1)
