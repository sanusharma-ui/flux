import { Menu, Tray, nativeImage } from "electron";
import type { DockEdge } from "../src/shared/types";

export interface TrayHandlers {
  onToggleExpand: () => void;
  onSetEdge: (edge: DockEdge) => void;
  onTogglePause: () => void;
  onEmergencyStop: () => void;
  onBackendSettings: () => void;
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

        // Warm amber outer ring
        if (dist >= 11.4 && dist <= 13.8) {
          const t = (y / size);
          r = Math.round(245 + t * 10);
          g = Math.round(158 - t * 51);
          b = Math.round(11 + t * 42);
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
    this.tray.setToolTip("FLUX — Edge AI Command HUD");
    this.tray.on("click", () => this.handlers.onToggleExpand());
    this.refresh(false, "right");
  }

  refresh(paused: boolean, dockEdge: DockEdge): void {
    const menu = Menu.buildFromTemplate([
      { label: "FLUX Command HUD", enabled: false },
      { type: "separator" },
      { label: "Toggle HUD (Ctrl+Space)", click: () => this.handlers.onToggleExpand() },
      {
        label: dockEdge === "right" ? "Dock to Left Edge" : "Dock to Right Edge",
        click: () => this.handlers.onSetEdge(dockEdge === "right" ? "left" : "right"),
      },
      { type: "separator" },
      {
        label: paused ? "Resume FLUX" : "Pause FLUX",
        click: () => this.handlers.onTogglePause(),
      },
      {
        label: "Emergency Stop (Ctrl+Shift+X)",
        click: () => this.handlers.onEmergencyStop(),
      },
      { label: "Backend API Settings...", click: () => this.handlers.onBackendSettings() },
      { type: "separator" },
      { label: "Terminate FLUX", click: () => this.handlers.onTerminate() },
    ]);
    this.tray.setContextMenu(menu);
  }

  destroy(): void {
    this.tray.destroy();
  }
}
