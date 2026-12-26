import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { app } from "electron";
import { existsSync } from "node:fs";
import path from "node:path";
import { createInterface } from "node:readline";
import type {
  BackendConfig,
  FluxStatus,
  KeysTestResult,
  MessageRole,
  SaveConfigResult,
  TraceCategory,
  TraceEvent,
  TraceLevel,
} from "../src/shared/types";

const TRACE_CATEGORIES = new Set<TraceCategory>(["VOICE", "AI", "LIVE", "OS", "IPC", "ERROR"]);
const TRACE_LEVELS = new Set<TraceLevel>(["info", "ok", "warn", "error"]);
const SECRET_RE = /(AIza[0-9A-Za-z\-_]{16,}|gsk_[0-9A-Za-z\-_]{16,}|nvapi-[0-9A-Za-z\-_]{16,})/g;
const NOISY_WARNING_RE =
  /PydanticDeprecatedSince|Core Pydantic V1 functionality isn't compatible|pkg_resources is deprecated|DeprecationWarning/i;

function redactLine(text: string): string {
  return text.replace(SECRET_RE, "[REDACTED]");
}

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
  onTrace: (trace: TraceEvent) => void;
  onDisconnect: (reason: string) => void;
}

/** Private stdio JSON-lines bridge between Electron and backend/runtime.py. */
export class PythonBridge {
  private child: ChildProcessWithoutNullStreams | null = null;
  private ready = false;
  private stopping = false;
  private stopped: Promise<void> = Promise.resolve();

  constructor(private callbacks: PythonBridgeCallbacks) {}

  start(hudHandle?: number): void {
    const installed = app.isPackaged;
    const root = installed ? path.join(process.resourcesPath, "backend")
      : process.env.FLUX_BACKEND_ROOT || path.resolve(__dirname, "../..");
    const host = path.join(root, "flux-backend.exe");
    if (!existsSync(installed ? host : path.join(root, "backend", "runtime.py"))) {
      this.callbacks.onDisconnect(installed ? "FLUX backend missing. Repair the installation."
        : "Python backend not found. Launch FLUX using `python main.py` from the project root.");
      return;
    }

    const pythonBin = installed ? host : process.env.FLUX_PYTHON || "python";
    const child = spawn(pythonBin, installed ? [] : ["-u", "-m", "backend.runtime"], {
      cwd: root,
      windowsHide: true,
      stdio: "pipe",
      env: { ...process.env, PYTHONIOENCODING: "utf-8", FLUX_UI_PID: String(process.pid),
        FLUX_HUD_HWND: String(hudHandle ?? 0),
        ...(installed ? { FLUX_DATA_DIR: app.getPath("userData") } : {}) },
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
        } else if (event.type === "trace") {
          const rawCat = typeof event.category === "string" ? event.category.toUpperCase() : "IPC";
          const category: TraceCategory = TRACE_CATEGORIES.has(rawCat as TraceCategory)
            ? (rawCat as TraceCategory)
            : "IPC";
          const rawLvl = typeof event.level === "string" ? event.level.toLowerCase() : "info";
          const level: TraceLevel = TRACE_LEVELS.has(rawLvl as TraceLevel) ? (rawLvl as TraceLevel) : "info";
          const stage = typeof event.stage === "string" && event.stage.trim() ? event.stage.trim() : "event";
          const detail = typeof event.detail === "string" ? redactLine(event.detail) : "";
          const meta =
            event.meta && typeof event.meta === "object" && !Array.isArray(event.meta)
              ? (event.meta as Record<string, unknown>)
              : undefined;
          const ts = typeof event.ts === "number" && Number.isFinite(event.ts) ? event.ts : Date.now();
          this.callbacks.onTrace({
            type: "trace",
            category,
            level,
            stage,
            detail,
            ...(meta ? { meta } : {}),
            ts,
          });
        }
      } catch {
        // Ignore malformed stdout lines from child process.
      }
    });

    let stderrBuf = "";
    const emitStderrLine = (rawLine: string) => {
      const line = rawLine.trim();
      if (!line) return;
      const isNoisy = NOISY_WARNING_RE.test(line);
      this.callbacks.onTrace({
        type: "trace",
        category: "ERROR",
        level: isNoisy ? "info" : "warn",
        stage: "python_stderr",
        detail: redactLine(line),
        ts: Date.now(),
      });
    };

    child.stderr.on("data", (chunk: Buffer) => {
      process.stderr.write(chunk);
      stderrBuf += chunk.toString("utf8");
      const lines = stderrBuf.split(/\r?\n/);
      stderrBuf = lines.pop() ?? "";
      for (const line of lines) {
        emitStderrLine(line);
      }
    });

    child.stdin.on("error", () => {
      this.ready = false;
    });

    child.once("error", () => {
      this.ready = false;
      this.callbacks.onDisconnect(installed ? "Could not start the installed FLUX backend."
        : "Could not start Python runtime. Run `python main.py` from the project root.");
    });

    child.once("close", () => {
      if (stderrBuf.trim()) {
        emitStderrLine(stderrBuf);
        stderrBuf = "";
      }
      rl.close();
      this.ready = false;
      if (!this.stopping) {
        this.callbacks.onDisconnect(installed ? "FLUX backend stopped unexpectedly. Restart FLUX."
          : "Python backend stopped unexpectedly. Check the terminal and restart `python main.py`.");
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

  async stop(): Promise<boolean> {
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
    const closed = async (ms: number) => {
      let timer: NodeJS.Timeout | undefined;
      try {
        return await Promise.race([
          this.stopped.then(() => true),
          new Promise<boolean>(resolve => { timer = setTimeout(() => resolve(false), ms); }),
        ]);
      } finally {
        clearTimeout(timer);
      }
    };
    if (await closed(2600)) return true;
    try { child?.kill(); } catch { return false; }
    return closed(2000);
  }
}
