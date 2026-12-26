import { HISTORY_LIMIT as MAX_TRACE_HISTORY } from "../public/diagnostics.js";
import { app, globalShortcut, ipcMain } from "electron";
import { randomUUID } from "node:crypto";
import type {
  BackendConfig,
  ChatMessage,
  FluxSettings,
  FluxSnapshot,
  FluxStatus,
  KeysTestResult,
  MessageRole,
  SaveConfigResult,
  TraceCategory,
  TraceEvent,
  TraceLevel,
  UpdateState,
} from "../src/shared/types";
import { exportDiagnosticPdfReport } from "./pdfReport";
import { PythonBridge } from "./pythonBridge";
import { SettingsStore } from "./settingsStore";
import { FluxTray } from "./tray";
import { WindowManager } from "./windowManager";
import { startUpdates } from "./updates";

const singleInstance = app.requestSingleInstanceLock();
if (!singleInstance) {
  app.quit();
}

let traceSequence = 0;
const TRACE_SECRET_RE = /(AIza[0-9A-Za-z\-_]{16,}|gsk_[0-9A-Za-z\-_]{16,}|nvapi-[0-9A-Za-z\-_]{16,})/g;

let status: FluxStatus = "connecting";
let connected = false;
let paused = false;
let telegramConnected = false;
let liveActive = false;
let liveMuted = false;
let auraPreview = false;
let quitting = false;
let messages: ChatMessage[] = [];
let traceHistory: TraceEvent[] = [];
let cachedBackendConfig: BackendConfig | null = null;
let pendingConfigResolvers: Array<(cfg: BackendConfig | null) => void> = [];
let pendingSaveResolvers: Array<(res: SaveConfigResult) => void> = [];
let pendingTestResolvers: Array<(res: KeysTestResult) => void> = [];
let pendingNvidiaModelResolvers: Array<(models: string[]) => void> = [];

let store: SettingsStore;
let windows: WindowManager;
let backend: PythonBridge;
let tray: FluxTray;
let updates: ReturnType<typeof startUpdates> | undefined;
let updateNotifiedVersion: string | undefined;
let updateState: UpdateState = {
  supported: false,
  currentVersion: app.getVersion(),
  status: "unsupported",
};

function isAuraActive(): boolean {
  if (liveActive) return true;
  const settings = store.get();
  if (!settings.screenAuraEnabled) return false;
  if (auraPreview) return true;
  return status === "listening" || status === "thinking" || status === "working";
}

function buildSnapshot(): FluxSnapshot {
  return {
    status,
    connected,
    paused,
    telegramConnected,
    liveActive,
    liveMuted,
    expanded: windows ? windows.isExpanded() : false,
    auraActive: isAuraActive(),
    auraPreview,
    settings: store.get(),
    messages,
    updateState,
  };
}

function redactSecretText(text: string): string {
  return text.replace(TRACE_SECRET_RE, "[REDACTED]");
}

function pushTrace(input: {
  category: TraceCategory;
  level: TraceLevel;
  stage: string;
  detail: string;
  meta?: Record<string, unknown>;
  ts?: number;
}): void {
  const entry: TraceEvent = {
    seq: ++traceSequence,
    type: "trace",
    category: input.category,
    level: input.level,
    stage: input.stage,
    detail: redactSecretText(input.detail),
    ...(input.meta ? { meta: input.meta } : {}),
    ts: typeof input.ts === "number" && Number.isFinite(input.ts) ? input.ts : Date.now(),
  };
  traceHistory.push(entry);
  if (traceHistory.length > MAX_TRACE_HISTORY) {
    traceHistory = traceHistory.slice(-MAX_TRACE_HISTORY);
  }
  windows?.sendToMonitor("flux:trace", entry);
}

function syncAll(): void {
  const snap = buildSnapshot();
  windows?.setAuraVisible(snap.auraActive);
  windows?.broadcast("flux:snapshot", snap);
  windows?.sendToMonitor("flux:snapshot", snap);
  tray?.refresh(paused, updateState);
}

function releaseHudFocus(): void {
  const hud = windows?.hud;
  if (hud && !hud.isDestroyed() && hud.isFocused()) {
    hud.blur();
    pushTrace({ category: "IPC", level: "info", stage: "hud_blur", detail: "Released HUD focus for desktop input" });
  }
}

function pushMessage(role: MessageRole, text: string): void {
  const clean = text.trim();
  if (!clean) return;
  messages = [
    ...messages.slice(-119),
    { id: randomUUID(), role, text: clean, timestamp: Date.now() },
  ];
  syncAll();
  if (role === "flux" && !liveActive && windows?.hud && !windows.hud.isDestroyed()) {
    windows.hud.webContents.send("flux:speech-reply", clean);
  }
}

async function terminateFlux(): Promise<void> {
  if (quitting) return;
  quitting = true;
  liveActive = false;
  liveMuted = false;
  windows?.broadcast("flux:guidance-clear", undefined);
  globalShortcut.unregisterAll();
  windows?.setAuraVisible(false);
  tray?.destroy();
  const backendClosed = await backend?.stop();
  updates?.stop(backendClosed === true);
  windows?.closeAll();
  app.quit();
}

async function installPendingUpdate(): Promise<boolean> {
  if (quitting || !updates || updates.getState().status !== "downloaded") return false;
  quitting = true;
  liveActive = false;
  liveMuted = false;
  windows?.broadcast("flux:guidance-clear", undefined);
  globalShortcut.unregisterAll();
  windows?.setAuraVisible(false);
  tray?.destroy();
  const backendClosed = await backend?.stop();
  if (backendClosed !== true) {
    updates.stop(false);
    windows?.closeAll();
    app.quit();
    return false;
  }
  windows?.closeAll();
  return updates.install();
}

function emergencyStop(): void {
  paused = true;
  liveActive = false;
  liveMuted = false;
  auraPreview = false;
  status = "paused";
  windows?.broadcast("flux:guidance-clear", undefined);
  if (connected) {
    pushTrace({
      category: "IPC",
      level: "warn",
      stage: "ipc:abort",
      detail: "Sending emergency stop / abort to Python backend",
    });
    backend.send({ type: "abort" });
  } else {
    pushMessage("system", "Emergency stop engaged. FLUX is paused.");
  }
  syncAll();
}

function setPausedState(nextPaused: boolean): void {
  paused = nextPaused;
  if (nextPaused) {
    liveActive = false;
    liveMuted = false;
    auraPreview = false;
    status = "paused";
    windows?.broadcast("flux:guidance-clear", undefined);
    pushTrace({
      category: "IPC",
      level: "info",
      stage: "ipc:pause",
      detail: "Sending pause to Python backend",
    });
    backend.send({ type: "pause" });
  } else {
    status = connected ? "idle" : "offline";
    pushTrace({
      category: "IPC",
      level: "info",
      stage: "ipc:resume",
      detail: "Sending resume to Python backend",
    });
    backend.send({ type: "resume" });
  }
  syncAll();
}

function requestBackendConfig(timeoutMs = 3000): Promise<BackendConfig | null> {
  if (!connected || !backend) return Promise.resolve(cachedBackendConfig);
  return new Promise<BackendConfig | null>((resolve) => {
    let settled = false;
    const done = (cfg: BackendConfig | null) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve(cfg);
    };
    const removeResolver = () => {
      const idx = pendingConfigResolvers.indexOf(done);
      if (idx >= 0) pendingConfigResolvers.splice(idx, 1);
    };
    const timer = setTimeout(() => {
      removeResolver();
      done(cachedBackendConfig);
    }, timeoutMs);
    pendingConfigResolvers.push(done);
    if (!backend.send({ type: "get_config" })) {
      removeResolver();
      done(cachedBackendConfig);
    }
  });
}

function registerIpc(): void {
  ipcMain.handle("flux:get-snapshot", () => buildSnapshot());

  ipcMain.handle("flux:open-monitor", () => {
    windows.openMonitorWindow();
  });

  ipcMain.handle("flux:open-welcome", () => {
    windows.openWelcomeWindow();
  });

  ipcMain.handle("flux:complete-onboarding", () => {
    store.update({ onboardingComplete: true });
    windows.closeWelcomeWindow();
    windows.ensureVisible(false);
    syncAll();
  });

  ipcMain.handle("flux:monitor-get-history", () => traceHistory.slice());

  ipcMain.handle("flux:monitor-clear-history", () => {
    traceHistory = [];
    traceSequence = 0;
  });

  ipcMain.handle("flux:monitor-export-pdf", async () => {
    if (!cachedBackendConfig && connected) {
      await requestBackendConfig(1200);
    }
    const exportedTraces = traceHistory.slice();
    const result = await exportDiagnosticPdfReport({
      parentWindow: windows?.monitor && !windows.monitor.isDestroyed() ? windows.monitor : null,
      traces: exportedTraces,
      snapshot: buildSnapshot(),
      backendConfig: cachedBackendConfig,
    });
    if (result.ok && result.path) {
      pushTrace({
        category: "IPC",
        level: "ok",
        stage: "monitor:export_pdf",
        detail: `Exported diagnostic PDF report to ${result.path}`,
        meta: { path: result.path, events: exportedTraces.length },
      });
    } else if (result.error) {
      pushTrace({
        category: "IPC",
        level: "error",
        stage: "monitor:export_pdf",
        detail: `Diagnostic PDF report export failed: ${result.error}`,
      });
    }
    return result;
  });

  ipcMain.handle("flux:send-chat", (_event, rawText: unknown) => {
    if (typeof rawText !== "string") return false;
    const text = rawText.trim();
    if (!text || text.length > 4000) return false;
    pushMessage("user", text);
    if (!connected) {
      pushMessage("system", "Backend is offline. Restart FLUX with `python main.py`.");
      return false;
    }
    pushTrace({
      category: "IPC",
      level: "info",
      stage: "ipc:chat",
      detail: `Sent chat (${text.length} chars)`,
    });
    return backend.send({ type: "chat", text });
  });

  ipcMain.handle("flux:action", (_event, action: unknown) => {
    if (action !== "listen" && action !== "weather" && action !== "telegram" && action !== "settings") {
      return false;
    }
    if (!connected) {
      pushMessage("system", "Backend is offline.");
      return false;
    }
    pushTrace({
      category: "IPC",
      level: "info",
      stage: `ipc:${action}`,
      detail:
        action === "listen"
          ? "Triggered 6-second voice listen"
          : `Sent action "${action}" to Python backend`,
    });
    return backend.send({ type: action });
  });

  ipcMain.handle("flux:toggle-live", () => {
    if (!connected) {
      pushMessage("system", "Backend is offline.");
      return;
    }
    pushTrace({
      category: "IPC",
      level: "info",
      stage: "ipc:live_toggle",
      detail: liveActive ? "Requesting Live Mode STOP" : "Requesting Live Mode START",
    });
    backend.send({ type: "live_toggle" });
  });

  ipcMain.handle("flux:set-live-muted", (_event, muted: unknown) => {
    if (!connected) return;
    const nextMuted = Boolean(muted);
    liveMuted = nextMuted;
    pushTrace({
      category: "IPC",
      level: "info",
      stage: "ipc:live_mute",
      detail: nextMuted ? "Muting Live microphone" : "Unmuting Live microphone",
      meta: { muted: nextMuted },
    });
    backend.send({ type: "live_mute", muted: nextMuted });
    syncAll();
  });

  ipcMain.handle("flux:set-paused", (_event, nextPaused: unknown) => {
    setPausedState(Boolean(nextPaused));
  });

  ipcMain.handle("flux:emergency-stop", () => {
    emergencyStop();
  });

  ipcMain.handle("flux:terminate", async () => {
    await terminateFlux();
  });

  ipcMain.handle("flux:set-expanded", (_event, nextExpanded: unknown) => {
    windows.setExpanded(Boolean(nextExpanded), Boolean(nextExpanded));
    syncAll();
  });

  ipcMain.handle("flux:set-aura-preview", (_event, nextPreview: unknown) => {
    auraPreview = Boolean(nextPreview);
    if (auraPreview && !store.get().screenAuraEnabled) {
      const updated = store.update({ screenAuraEnabled: true });
      windows.updateSettings(updated);
    }
    syncAll();
  });

  ipcMain.handle("flux:update-settings", (_event, patch: unknown) => {
    const safePatch = (patch && typeof patch === "object" ? patch : {}) as Partial<FluxSettings>;
    const updated = store.update(safePatch);
    if (!updated.screenAuraEnabled) {
      auraPreview = false;
    } else if (safePatch.auraTheme !== undefined) {
      auraPreview = true;
    }
    windows.updateSettings(updated);
    syncAll();
    return updated;
  });

  ipcMain.handle("flux:nudge-vertical", (_event, deltaPx: unknown) => {
    if (typeof deltaPx !== "number" || !Number.isFinite(deltaPx)) return;
    windows.nudgeVertical(deltaPx);
  });

  ipcMain.on("flux:request-hud-layout", (event) => {
    if (event.sender === windows.hud?.webContents) windows.sendHudLayout();
  });
  ipcMain.on("flux:dock-revealed", (event, revealed: unknown) => {
    if (event.sender === windows.hud?.webContents) windows.setDockRevealed(revealed === true);
  });

  ipcMain.handle("flux:move-window", (_event, dx: unknown, dy: unknown) => {
    if (typeof dx !== "number" || typeof dy !== "number" || !Number.isFinite(dx) || !Number.isFinite(dy)) return;
    windows.moveWindowBy(dx, dy);
  });

  ipcMain.handle("flux:clear-messages", () => {
    messages = [];
    syncAll();
  });

  ipcMain.handle("flux:get-backend-config", () => requestBackendConfig(3000));

  ipcMain.handle("flux:save-backend-config", (_event, values: unknown) => {
    if (!connected || !values || typeof values !== "object") {
      return { ok: false, message: "Backend is offline. Restart FLUX with `python main.py`." };
    }
    const safeFields = Object.keys(values as Record<string, unknown>);
    pushTrace({
      category: "IPC",
      level: "info",
      stage: "ipc:save_config",
      detail: `Saving backend config (${safeFields.length} fields; secrets omitted)`,
      meta: { fields: safeFields },
    });
    return new Promise<SaveConfigResult>((resolve) => {
      const timer = setTimeout(() => resolve({ ok: false, message: "Timed out saving settings." }), 5000);
      pendingSaveResolvers.push((res) => {
        clearTimeout(timer);
        resolve(res);
      });
      if (!backend.send({ type: "save_config", values })) {
        clearTimeout(timer);
        resolve({ ok: false, message: "Could not reach Python backend." });
      }
    });
  });

  ipcMain.handle("flux:test-backend-keys", () => {
    if (!connected) {
      return { ok: false, detail: "Backend is offline." };
    }
    pushTrace({
      category: "IPC",
      level: "info",
      stage: "ipc:test_keys",
      detail: "Testing configured provider API keys",
    });
    return new Promise<KeysTestResult>((resolve) => {
      const timer = setTimeout(() => resolve({ ok: false, detail: "Key test timed out." }), 20000);
      pendingTestResolvers.push((res) => {
        clearTimeout(timer);
        resolve(res);
      });
      if (!backend.send({ type: "test_keys" })) {
        clearTimeout(timer);
        resolve({ ok: false, detail: "Could not reach Python backend." });
      }
    });
  });

  ipcMain.handle("flux:list-nvidia-models", (_event, apiKey: unknown) => {
    if (!connected) return [];
    return new Promise<string[]>((resolve) => {
      const timer = setTimeout(() => resolve([]), 15000);
      pendingNvidiaModelResolvers.push((models) => {
        clearTimeout(timer);
        resolve(models);
      });
      if (!backend.send({ type: "list_nvidia_models", apiKey: typeof apiKey === "string" ? apiKey : "" })) {
        clearTimeout(timer);
        resolve([]);
      }
    });
  });

  ipcMain.handle("flux:check-for-updates", async () => {
    if (!updates) return updateState;
    updateState = await updates.check();
    syncAll();
    return updateState;
  });

  ipcMain.handle("flux:install-update", () => installPendingUpdate());
}

function registerShortcuts(): void {
  globalShortcut.register("CommandOrControl+Space", () => {
    windows.ensureVisible(true);
    const next = !windows.isExpanded();
    windows.setExpanded(next, next);
    syncAll();
  });

  globalShortcut.register("CommandOrControl+Shift+X", () => {
    emergencyStop();
  });
}

app.whenReady().then(() => {
  store = new SettingsStore();
  windows = new WindowManager(store.get(), (x, y) => {
    store.update({ windowX: x, windowY: y });
  }, pushTrace);

  backend = new PythonBridge({
    onReady: () => {
      connected = true;
      status = paused ? "paused" : "idle";
      pushTrace({
        category: "IPC",
        level: "ok",
        stage: "backend_ready",
        detail: "Python backend connected and ready",
      });
      pushMessage("system", "FLUX core online. Say 'Hey Flux', press Ctrl+Space, or type a command.");
      backend?.send({ type: "get_config" });
    },
    onMessage: (role, text) => {
      if (liveActive && role === "user") releaseHudFocus();
      pushMessage(role, text);
    },
    onState: (nextStatus) => {
      if (nextStatus !== status && (nextStatus === "working" || nextStatus === "listening")) {
        releaseHudFocus();
      }
      status = nextStatus;
      if (nextStatus === "paused") paused = true;
      if (nextStatus === "idle") paused = false;
      syncAll();
    },
    onTelegramState: (isConnected) => {
      telegramConnected = isConnected;
      syncAll();
    },
    onLiveState: (active, muted) => {
      const wasActive = liveActive;
      liveActive = active;
      liveMuted = active ? muted : false;
      if (active && !wasActive) {
        windows.setExpanded(false);
        windows.hud?.blur();
      }
      if (wasActive && !active) {
        windows?.broadcast("flux:guidance-clear", undefined);
      }
      syncAll();
    },
    onActionPoint: (x, y, tool) => {
      windows?.broadcast("flux:action-point", {
        id: randomUUID(),
        x,
        y,
        tool,
        timestamp: Date.now(),
      });
    },
    onGuidanceHighlight: ({ x, y, width, height, label, duration }) => {
      windows?.broadcast("flux:guidance-highlight", {
        id: randomUUID(),
        x,
        y,
        width,
        height,
        label,
        duration,
        timestamp: Date.now(),
      });
    },
    onGuidanceClear: () => {
      windows?.broadcast("flux:guidance-clear", undefined);
    },
    onConfigData: (cfg) => {
      cachedBackendConfig = cfg;
      pushTrace({
        category: "IPC",
        level: "info",
        stage: "config_sync",
        detail: `Providers: vision=${cfg.visionProvider}, gemini=${cfg.geminiConfigured ? "SET" : "MISSING"}, groq=${cfg.groqConfigured ? "SET" : "MISSING"}, nvidia=${cfg.nvidiaConfigured ? "SET" : "MISSING"}`,
        meta: {
          visionProvider: cfg.visionProvider,
          geminiModel: cfg.geminiModel,
          geminiLiveModel: cfg.geminiLiveModel,
          groqModel: cfg.groqModel,
          nvidiaModel: cfg.nvidiaModel,
          whisperModel: cfg.whisperModel,
          geminiConfigured: cfg.geminiConfigured,
          groqConfigured: cfg.groqConfigured,
          nvidiaConfigured: cfg.nvidiaConfigured,
        },
      });
      const resolvers = pendingConfigResolvers.splice(0);
      for (const resolve of resolvers) resolve(cfg);
    },
    onConfigSaved: (res) => {
      const resolvers = pendingSaveResolvers.splice(0);
      for (const resolve of resolvers) resolve(res);
    },
    onKeysTestResult: (res) => {
      pushTrace({
        category: "AI",
        level: res.ok ? "ok" : "warn",
        stage: "keys_test",
        detail: res.detail || (res.ok ? "API keys verified" : "API key test returned errors"),
      });
      const resolvers = pendingTestResolvers.splice(0);
      for (const resolve of resolvers) resolve(res);
    },
    onNvidiaModels: (models) => {
      const resolvers = pendingNvidiaModelResolvers.splice(0);
      for (const resolve of resolvers) resolve(models);
    },
    onTrace: (trace) => {
      pushTrace(trace);
    },
    onDisconnect: (reason) => {
      connected = false;
      telegramConnected = false;
      liveActive = false;
      liveMuted = false;
      status = "offline";
      pushTrace({
        category: "ERROR",
        level: "error",
        stage: "backend_disconnect",
        detail: reason,
      });
      windows?.broadcast("flux:guidance-clear", undefined);
      pushMessage("system", reason);
    },
  });

  tray = new FluxTray({
    onToggleExpand: () => {
      windows.ensureVisible(true);
      const next = !windows.isExpanded();
      windows.setExpanded(next, next);
      syncAll();
    },
    onResetPosition: () => {
      windows.resetPositionAndShow();
      syncAll();
    },
    onTogglePause: () => setPausedState(!paused),
    onEmergencyStop: () => emergencyStop(),
    onOpenMonitor: () => windows.openMonitorWindow(),
    onBackendSettings: () => {
      if (connected) backend.send({ type: "settings" });
    },
    onCheckForUpdates: () => {
      if (updates) void updates.check();
    },
    onInstallUpdate: () => {
      void installPendingUpdate();
    },
    onTerminate: () => {
      void terminateFlux();
    },
  });

  registerIpc();
  windows.createAll();
  if (!store.get().onboardingComplete) {
    windows.openWelcomeWindow();
  }
  registerShortcuts();
  backend.start(process.platform === "win32" ? windows.hud?.getNativeWindowHandle().readUInt32LE(0) : undefined);
  if (app.isPackaged && process.platform === "win32") {
    try {
      updates = startUpdates({
        currentVersion: app.getVersion(),
        onTrace: (stage, failed, detail) => {
          if (!quitting) {
            pushTrace({
              category: "IPC",
              level: failed ? "warn" : "info",
              stage: "auto_update",
              detail: detail ? `${stage}: ${detail}` : stage,
            });
          }
        },
        onState: (next) => {
          updateState = next;
          if (!quitting) {
            if (next.status === "downloaded") {
              const tag = next.availableVersion ?? "latest";
              if (updateNotifiedVersion !== tag) {
                updateNotifiedVersion = tag;
                pushMessage("system", `Update v${tag} is ready. Click Restart & Update or quit FLUX to install.`);
              }
            }
            syncAll();
          }
        },
      });
      updateState = updates.getState();
    } catch {
      updateState = {
        supported: false,
        currentVersion: app.getVersion(),
        status: "error",
        error: "Updater unavailable",
      };
      pushTrace({ category: "IPC", level: "warn", stage: "auto_update", detail: "Updater unavailable" });
    }
  }
  tray.refresh(paused, updateState);

  app.on("second-instance", () => {
    windows.setExpanded(true, true);
    syncAll();
  });
});

app.on("window-all-closed", () => {
  if (!quitting) {
    // Keep alive in tray unless terminated explicitly.
  }
});

app.on("before-quit", (event) => {
  if (!quitting) {
    event.preventDefault();
    void terminateFlux();
  }
});
