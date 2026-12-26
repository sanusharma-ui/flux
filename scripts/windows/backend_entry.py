"""Frozen stdio host. Child processes must enter a worker before starting Qt."""
import multiprocessing
import sys


def run():
    mode = sys.argv[1:2]
    if mode == ["--whisper-worker"]:
        from backend.voiceEngine.whisper_worker import main
    elif mode == ["--telegram-worker"]:
        del sys.argv[1]
        from backend.voiceEngine.telegram_voice import main
    elif mode == ["--check-imports"]:
        # Exercise dynamic imports and native libraries without initializing a
        # microphone, loading a model, or using a saved API credential.
        import av
        import sounddevice
        import onnxruntime
        from faster_whisper import WhisperModel
        from google.genai import Client
        from backend.browser_engine.browser_bridge import _DOM_INSPECT_JS
        if not _DOM_INSPECT_JS:
            raise RuntimeError("Missing browser scripts")
        return 0
    elif not mode:
        from backend.runtime import main
    else:
        return 2
    return main()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(run())
