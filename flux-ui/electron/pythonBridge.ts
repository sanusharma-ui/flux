import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { createInterface } from "node:readline";
import type { BackendConfig, FluxStatus, KeysTestResult, MessageRole, SaveConfigResult } from "../src/shared/types";

export interface PythonBridgeCallbacks {
  onReady: () => void;
  onMessage: (role: MessageRole, text: string) => void;
  onState: (status: FluxStatus) => void;
  onTelegramState: (connected: boolean) => void;
  onLiveState: (active: boolean, muted: boolean) => void;
  onActionPoint: (x: number, y: number, tool: string) => void;
  onGuidanceHighlight: (highlight: {
    x: number;
    y: number;
    width: number;
    height: number;
    label: string;
    duration: number;
  }) => void;
  onGuidanceClear: () => void;
  onConfigData: (config: BackendConfig) => void;
  onConfigSaved: (result: SaveConfigResult) => void;
  onKeysTestResult: (result: KeysTestResult) => void;
  onNvidiaModels: (models: string[]) => void;
  onDisconnect: (reason: string) => void;
}

/** Private stdio JSON-lines bridge between Electron and backend/runtime.py. */
export class PythonBridge {
  private child: ChildProcessWithoutNullStreams | null = null;
  private ready = false;
  private stopping = false;
  private stopped: Promise<void> = Promise.resolve();

  constructor(private callbacks: PythonBridgeCallbacks) {}

  start(): void {
    const root = process.env.FLUX_BACKEND_ROOT || path.resolve(__dirname, "../..");
    if (!existsSync(path.join(root, "backend", "runtime.py"))) {
      this.callbacks.onDisconnect("Python backend not found. Launch FLUX using `python main.py` from the project root.");
      return;
    }

    const pythonBin = process.env.FLUX_PYTHON || "python";
    const child = spawn(pythonBin, ["-u", "-m", "backend.runtime"], {
      cwd: root,
      windowsHide: true,
      stdio: "pipe",
      env: { ...process.env, PYTHONIOENCODING: "utf-8" },
    });

    this.child = child;
    this.stopped = new Promise((resolve) => {
      child.once("close", () => resolve());
    });

    const rl = createInterface({ input: child.stdout });
    rl.on("line", (line) => {
      if (!line.trim()) return;
      try {
        const event = JSON.parse(line) as Record<string, unknown>;
        if (event.type === "ready" && !this.stopping && !this.ready) {
          this.ready = true;
          this.callbacks.onReady();
        } else if (event.type === "message" && typeof event.text === "string") {
          const rawRole = event.role;
          const role: MessageRole =
            rawRole === "user" ? "user" : rawRole === "flux" || rawRole === "sunday" ? "flux" : "system";
          const text = event.text;
          for (let i = 0; i < text.length; i += 4000) {
            this.callbacks.onMessage(role, text.slice(i, i + 4000));
          }
        } else if (event.type === "state" && typeof event.status === "string") {
          const status = this.normalizeStatus(event.status);
          this.callbacks.onState(status);
        } else if (event.type === "telegram_state" && typeof event.connected === "boolean") {
          this.callbacks.onTelegramState(event.connected);
        } else if (event.type === "live_state" && typeof event.active === "boolean") {
          this.callbacks.onLiveState(event.active, Boolean(event.muted));
        } else if (
          event.type === "action_point" &&
          typeof event.x === "number" &&
          typeof event.y === "number" &&
          typeof event.tool === "string"
        ) {
          this.callbacks.onActionPoint(event.x, event.y, event.tool);
        } else if (
          event.type === "guidance_highlight" &&
          typeof event.x === "number" &&
          typeof event.y === "number"
        ) {
          this.callbacks.onGuidanceHighlight({
            x: event.x,
            y: event.y,
            width: typeof event.width === "number" && Number.isFinite(event.width) ? event.width : 120,
            height: typeof event.height === "number" && Number.isFinite(event.height) ? event.height : 60,
            label: typeof event.label === "string" ? event.label : "",
            duration: typeof event.duration === "number" && Number.isFinite(event.duration) ? event.duration : 6,
          });
        } else if (event.type === "guidance_clear") {
          this.callbacks.onGuidanceClear();
        } else if (event.type === "config_data" && event.config && typeof event.config === "object") {
          this.callbacks.onConfigData(event.config as BackendConfig);
        } else if (event.type === "config_saved") {
          this.callbacks.onConfigSaved({
            ok: Boolean(event.ok),
            message: typeof event.message === "string" ? event.message : "",
          });
        } else if (event.type === "keys_test_result") {
          this.callbacks.onKeysTestResult({
            ok: Boolean(event.ok),
            nvidia: typeof event.nvidia === "string" ? event.nvidia : undefined,
            gemini: typeof event.gemini === "string" ? event.gemini : undefined,
            groq: typeof event.groq === "string" ? event.groq : undefined,
            detail: typeof event.detail === "string" ? event.detail : "",
          });
        } else if (event.type === "nvidia_models") {
          const models = Array.isArray(event.models)
            ? event.models.filter((m): m is string => typeof m === "string")
            : [];
          this.callbacks.onNvidiaModels(models);
        }
      } catch {
        // Ignore malformed stdout lines from child process.
      }
    });

    child.stderr.on("data", (chunk: Buffer) => {
      process.stderr.write(chunk);
    });

    child.stdin.on("error", () => {
      this.ready = false;
    });

    child.once("error", () => {
      this.ready = false;
      this.callbacks.onDisconnect("Could not start Python runtime. Run `python main.py` from the project root.");
    });

    child.once("close", () => {
      rl.close();
      this.ready = false;
      if (!this.stopping) {
        this.callbacks.onDisconnect("Python backend stopped unexpectedly. Check the terminal and restart `python main.py`.");
      }
    });
  }

  private normalizeStatus(raw: string): FluxStatus {
    switch (raw) {
      case "idle":
      case "listening":
      case "thinking":
      case "working":
      case "paused":
      case "error":
        return raw;
      default:
        return "idle";
    }
  }

  send(payload: Record<string, unknown>): boolean {
    if (!this.child || this.child.stdin.destroyed || !this.ready || this.stopping) {
      return false;
    }
    this.child.stdin.write(JSON.stringify(payload) + "\n");
    return true;
  }

  async stop(): Promise<void> {
    if (this.stopping) return this.stopped;
    this.stopping = true;
    this.ready = false;
    const child = this.child;
    if (child && !child.stdin.destroyed) {
      try {
        child.stdin.end(JSON.stringify({ type: "shutdown" }) + "\n");
      } catch {
        // Ignore pipe write errors on shutdown.
      }
    }
    const timeout = new Promise<void>((resolve) => {
      setTimeout(() => {
        if (child && !child.killed) {
          try {
            child.kill();
          } catch {
            // Ignore kill errors.
          }
        }
        resolve();
      }, 2600);
    });
    await Promise.race([this.stopped, timeout]);
  }
}
