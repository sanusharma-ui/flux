import { BrowserWindow, screen } from "electron";
import path from "node:path";
import type { FluxSettings } from "../src/shared/types";

const COLLAPSED_WIDTH = 72;
const COLLAPSED_HEIGHT = 248;
const EXPANDED_WIDTH = 448;
const EXPANDED_HEIGHT = 644;

export class WindowManager {
  public hud: BrowserWindow | null = null;
  public aura: BrowserWindow | null = null;
  private expanded = false;
  private settings: FluxSettings;

  constructor(initialSettings: FluxSettings) {
    this.settings = initialSettings;
  }

  private rendererTarget(hash?: string): { url?: string; file?: string; hash?: string } {
    const devUrl = process.env.FLUX_DEV_URL;
    if (devUrl) {
      return { url: hash ? `${devUrl}#${hash}` : devUrl };
    }
    return {
      file: path.resolve(__dirname, "../dist/index.html"),
      hash,
    };
  }

  private loadPage(win: BrowserWindow, hash?: string): void {
    const target = this.rendererTarget(hash);
    if (target.url) {
      void win.loadURL(target.url);
    } else if (target.file) {
      void win.loadFile(target.file, target.hash ? { hash: target.hash } : undefined);
    }
  }

  createAll(): void {
    const preload = path.resolve(__dirname, "preload.cjs");

    this.hud = new BrowserWindow({
      width: COLLAPSED_WIDTH,
      height: COLLAPSED_HEIGHT,
      frame: false,
      transparent: true,
      resizable: false,
      maximizable: false,
      minimizable: false,
      fullscreenable: false,
      hasShadow: false,
      skipTaskbar: true,
      alwaysOnTop: this.settings.alwaysOnTop,
      backgroundColor: "#00000000",
      show: false,
      webPreferences: {
        preload,
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: false,
      },
    });

    if (this.settings.alwaysOnTop) {
      this.hud.setAlwaysOnTop(true, "floating");
    }

    this.hud.once("ready-to-show", () => {
      this.repositionHud();
      this.hud?.show();
    });

    this.loadPage(this.hud);

    // Full-screen transparent click-through overlay for active watching aura & future Phase 2 visual guidance.
    const primary = screen.getPrimaryDisplay().bounds;
    this.aura = new BrowserWindow({
      x: primary.x,
      y: primary.y,
      width: primary.width,
      height: primary.height,
      frame: false,
      transparent: true,
      resizable: false,
      movable: false,
      focusable: false,
      skipTaskbar: true,
      hasShadow: false,
      alwaysOnTop: true,
      backgroundColor: "#00000000",
      show: false,
      webPreferences: {
        preload,
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: false,
      },
    });

    this.aura.setAlwaysOnTop(true, "screen-saver");
    this.aura.setIgnoreMouseEvents(true, { forward: true });
    this.loadPage(this.aura, "aura");

    screen.on("display-metrics-changed", () => {
      this.repositionHud();
      this.repositionAura();
    });
  }

  updateSettings(settings: FluxSettings): void {
    this.settings = settings;
    if (this.hud && !this.hud.isDestroyed()) {
      this.hud.setAlwaysOnTop(settings.alwaysOnTop, settings.alwaysOnTop ? "floating" : "normal");
      this.repositionHud();
    }
  }

  setExpanded(expanded: boolean, focus = false): void {
    this.expanded = expanded;
    this.repositionHud();
    if (expanded && focus && this.hud && !this.hud.isDestroyed()) {
      this.hud.show();
      this.hud.focus();
      this.hud.webContents.send("flux:focus-composer");
    }
  }

  isExpanded(): boolean {
    return this.expanded;
  }

  nudgeVertical(deltaPx: number): number {
    const work = screen.getPrimaryDisplay().workArea;
    const height = this.currentHudHeight(work.height);
    const maxTravel = Math.max(1, work.height - height);
    const currentY = Math.round(this.settings.verticalRatio * maxTravel);
    const nextY = Math.min(maxTravel, Math.max(0, currentY + deltaPx));
    const nextRatio = Math.min(0.95, Math.max(0.05, nextY / maxTravel));
    this.settings = { ...this.settings, verticalRatio: nextRatio };
    this.repositionHud();
    return nextRatio;
  }

  private currentHudHeight(workHeight: number): number {
    return this.expanded ? Math.min(EXPANDED_HEIGHT, Math.max(460, workHeight - 36)) : COLLAPSED_HEIGHT;
  }

  repositionHud(): void {
    if (!this.hud || this.hud.isDestroyed()) return;
    const work = screen.getPrimaryDisplay().workArea;
    const width = this.expanded ? EXPANDED_WIDTH : COLLAPSED_WIDTH;
    const height = this.currentHudHeight(work.height);
    const x = this.settings.dockEdge === "right"
      ? work.x + work.width - width
      : work.x;
    const maxY = Math.max(0, work.height - height);
    const y = work.y + Math.round(this.settings.verticalRatio * maxY);
    this.hud.setBounds({ x, y, width, height }, false);
  }

  repositionAura(): void {
    if (!this.aura || this.aura.isDestroyed()) return;
    const bounds = screen.getPrimaryDisplay().bounds;
    this.aura.setBounds(bounds, false);
  }

  setAuraVisible(visible: boolean): void {
    if (!this.aura || this.aura.isDestroyed()) return;
    if (visible) {
      this.repositionAura();
      this.aura.showInactive();
      this.aura.setIgnoreMouseEvents(true, { forward: true });
    } else {
      this.aura.hide();
    }
  }

  broadcast(channel: string, payload: unknown): void {
    if (this.hud && !this.hud.isDestroyed()) {
      this.hud.webContents.send(channel, payload);
    }
    if (this.aura && !this.aura.isDestroyed()) {
      this.aura.webContents.send(channel, payload);
    }
  }

  closeAll(): void {
    if (this.aura && !this.aura.isDestroyed()) {
      this.aura.destroy();
    }
    if (this.hud && !this.hud.isDestroyed()) {
      this.hud.destroy();
    }
  }
}
