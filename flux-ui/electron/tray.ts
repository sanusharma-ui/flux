import { Menu, Tray, nativeImage } from "electron";
import type { UpdateState } from "../src/shared/types";

export interface TrayHandlers {
  onToggleExpand: () => void;
  onResetPosition: () => void;
  onTogglePause: () => void;
  onEmergencyStop: () => void;
  onOpenMonitor: () => void;
  onBackendSettings: () => void;
  onCheckForUpdates: () => void;
  onInstallUpdate: () => void;
  onTerminate: () => void;
}

/** Generate a crisp 32x32 obsidian + molten-amber FLUX tray icon in-memory (no external assets needed). */
function createFluxTrayIcon() {
  const size = 32;
  const buf = Buffer.alloc(size * size * 4);
  const cx = (size - 1) / 2;
  const cy = (size - 1) / 2;

  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const idx = (y * size + x) * 4;
      const dx = x - cx;
      const dy = y - cy;
      const dist = Math.hypot(dx, dy);

      // Default transparent
      let r = 0;
      let g = 0;
      let b = 0;
      let a = 0;

      if (dist <= 14.5) {
        // Obsidian disc background
        r = 14;
        g = 12;
        b = 17;
        a = 255;

        // Warm amber (#FFB020) outer ring
        if (dist >= 11.4 && dist <= 13.8) {
          r = 255;
          g = 176;
          b = 32;
        }

        // Geometric "F" / Flux spark inside center
        const inVertical = x >= 11 && x <= 14 && y >= 8 && y <= 23;
        const inTopBar = x >= 11 && x <= 21 && y >= 8 && y <= 11;
        const inMidBar = x >= 11 && x <= 19 && y >= 14 && y <= 17;
        if (inVertical || inTopBar || inMidBar) {
          r = 250;
          g = 247;
          b = 242;
        }
      }

      // Electron createFromBitmap uses BGRA on Windows
      buf[idx] = b;
      buf[idx + 1] = g;
      buf[idx + 2] = r;
      buf[idx + 3] = a;
    }
  }

  return nativeImage.createFromBitmap(buf, { width: size, height: size });
}

export class FluxTray {
  private tray: Tray;

  constructor(private handlers: TrayHandlers) {
    this.tray = new Tray(createFluxTrayIcon());
    this.tray.setToolTip("FLUX — Floating AI Assistant");
    this.tray.on("click", () => this.handlers.onToggleExpand());
    this.refresh(false);
  }

  refresh(paused: boolean, updateState?: UpdateState): void {
    const title = updateState?.currentVersion ? `FLUX v${updateState.currentVersion}` : "FLUX";
    let updateItem: Electron.MenuItemConstructorOptions;
    if (!updateState?.supported) {
      updateItem = { label: "Auto-Update (Installed App Only)", enabled: false };
    } else if (updateState.status === "downloaded") {
      const target = updateState.availableVersion ? `v${updateState.availableVersion}` : "latest";
      updateItem = {
        label: `Restart & Update to ${target}`,
        click: () => this.handlers.onInstallUpdate(),
      };
    } else if (updateState.status === "downloading") {
      updateItem = { label: `Downloading Update (${updateState.progress ?? 0}%)...`, enabled: false };
    } else if (updateState.status === "checking" || updateState.status === "available") {
      updateItem = { label: "Checking for Updates...", enabled: false };
    } else {
      updateItem = { label: "Check for Updates", click: () => this.handlers.onCheckForUpdates() };
    }

    const menu = Menu.buildFromTemplate([
      { label: title, enabled: false },
      { type: "separator" },
      { label: "Toggle FLUX (Ctrl+Space)", click: () => this.handlers.onToggleExpand() },
      { label: "Bring HUD to Front / Reset Position", click: () => this.handlers.onResetPosition() },
      { type: "separator" },
      {
        label: paused ? "Resume FLUX" : "Pause FLUX",
        click: () => this.handlers.onTogglePause(),
      },
      {
        label: "Emergency Stop (Ctrl+Shift+X)",
        click: () => this.handlers.onEmergencyStop(),
      },
      { label: "Activity Monitor (Debug)", click: () => this.handlers.onOpenMonitor() },
      { label: "Backend API Settings...", click: () => this.handlers.onBackendSettings() },
      updateItem,
      { type: "separator" },
      { label: "Quit FLUX", click: () => this.handlers.onTerminate() },
    ]);
    this.tray.setContextMenu(menu);
  }

  destroy(): void {
    this.tray.destroy();
  }
}
