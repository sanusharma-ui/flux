import type { UpdateState } from "../src/shared/types";

// The updater is external to esbuild. Development launches never load it or poll a feed.
type TraceReporter = (stage: string, failed?: boolean, detail?: string) => void;
type StateReporter = (state: UpdateState) => void;

interface UpdateInfoLike {
  version?: string;
}

interface ProgressLike {
  percent?: number;
}

export interface Updater {
  autoDownload: boolean;
  autoInstallOnAppQuit: boolean;
  allowPrerelease: boolean;
  allowDowngrade: boolean;
  disableWebInstaller: boolean;
  on(event: string, listener: (...args: unknown[]) => void): unknown;
  checkForUpdates(): Promise<{ downloadPromise?: Promise<unknown> | null } | null>;
  quitAndInstall(isSilent?: boolean, isForceRunAfter?: boolean): void;
}

export interface StartUpdatesOptions {
  currentVersion: string;
  onTrace: TraceReporter;
  onState?: StateReporter;
  updater?: Updater;
}

function normalizeError(err: unknown): string {
  const raw = err instanceof Error ? err.message : typeof err === "string" ? err : "Update check failed";
  const firstLine = raw.split(/\r?\n/, 1)[0]?.trim() || "Update check failed";
  return firstLine.length > 140 ? `${firstLine.slice(0, 137)}...` : firstLine;
}

export function startUpdates(options: StartUpdatesOptions) {
  const updater: Updater = options.updater ?? require("electron-updater").autoUpdater;
  updater.autoDownload = true;
  updater.autoInstallOnAppQuit = true;
  updater.allowPrerelease = false;
  updater.allowDowngrade = false;
  updater.disableWebInstaller = true;

  let busy = false;
  let downloaded = false;
  let stopped = false;
  let state: UpdateState = {
    supported: true,
    currentVersion: options.currentVersion,
    status: "idle",
  };

  const publish = (patch: Partial<UpdateState>) => {
    state = { ...state, ...patch };
    options.onState?.({ ...state });
  };

  updater.on("error", (err: unknown) => {
    if (stopped || downloaded) return;
    const message = normalizeError(err);
    publish({ status: "error", error: message, lastCheckedAt: Date.now() });
    options.onTrace("error", true, message);
  });

  updater.on("update-available", (info: unknown) => {
    if (stopped) return;
    const version = (info as UpdateInfoLike | undefined)?.version;
    publish({
      status: "available",
      availableVersion: version,
      progress: 0,
      error: undefined,
    });
    options.onTrace("available", false, version ? `Update v${version} available` : "Update available");
  });

  updater.on("download-progress", (progressObj: unknown) => {
    if (stopped || downloaded) return;
    const rawPercent = (progressObj as ProgressLike | undefined)?.percent;
    if (typeof rawPercent !== "number" || !Number.isFinite(rawPercent)) return;
    const pct = Math.max(0, Math.min(100, Math.round(rawPercent)));
    if (state.status === "downloading" && state.progress === pct) return;
    publish({ status: "downloading", progress: pct, error: undefined });
  });

  updater.on("update-not-available", () => {
    if (stopped || downloaded) return;
    publish({
      status: "up-to-date",
      availableVersion: undefined,
      progress: undefined,
      error: undefined,
      lastCheckedAt: Date.now(),
    });
    options.onTrace("current", false, `FLUX v${options.currentVersion} is up to date`);
  });

  updater.on("update-downloaded", (info: unknown) => {
    if (stopped) return;
    downloaded = true;
    const version = (info as UpdateInfoLike | undefined)?.version ?? state.availableVersion;
    publish({
      status: "downloaded",
      availableVersion: version,
      progress: 100,
      error: undefined,
      lastCheckedAt: Date.now(),
    });
    options.onTrace("ready_on_quit", false, version ? `Update v${version} ready to install` : "Update ready to install");
  });

  async function check(): Promise<UpdateState> {
    if (busy || stopped || downloaded) return { ...state };
    busy = true;
    try {
      publish({ status: "checking", error: undefined });
      options.onTrace("checking", false, "Checking GitHub Releases for updates");
      const result = await updater.checkForUpdates();
      await result?.downloadPromise;
    } catch (err) {
      // Network errors, missing initial releases and rejected downloads are nonfatal.
      const message = normalizeError(err);
      if (!downloaded) {
        publish({ status: "error", error: message, lastCheckedAt: Date.now() });
      }
      options.onTrace("deferred", true, message);
    } finally {
      busy = false;
    }
    return { ...state };
  }

  const first = setTimeout(() => {
    void check();
  }, 15_000);
  const interval = setInterval(() => {
    void check();
  }, 4 * 60 * 60 * 1000);

  return {
    check,
    getState(): UpdateState {
      return { ...state };
    },
    install(): boolean {
      if (!downloaded || stopped) return false;
      stopped = true;
      clearTimeout(first);
      clearInterval(interval);
      updater.quitAndInstall(false, true);
      return true;
    },
    stop(backendClosed: boolean) {
      stopped = true;
      clearTimeout(first);
      clearInterval(interval);
      // Never invoke quitAndInstall during Live, desktop jobs or voice input.
      // The NSIS quit hook runs only on normal exit after backend shutdown.
      if (!backendClosed) updater.autoInstallOnAppQuit = false;
    },
  };
}
