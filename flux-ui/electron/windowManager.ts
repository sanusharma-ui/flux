import { app, BrowserWindow, screen, type Rectangle } from "electron";
import path from "node:path";
import type { FluxSettings, TraceEvent } from "../src/shared/types";
import { BAR_HEIGHT, BAR_WIDTH, barBounds, layoutHud, type HudLayout } from "../src/shared/hudLayout";

export class WindowManager {
  public hud: BrowserWindow | null = null;
  public aura: BrowserWindow | null = null;
  public monitor: BrowserWindow | null = null;
  public welcome: BrowserWindow | null = null;
  private expanded = false;
  private settings: FluxSettings;
  private anchorPos: { x: number; y: number } | null = null;
  private layout!: HudLayout;
  private dockRevealed = false;
  private auraVisible = false;
  private onPositionSaved?: (x: number, y: number) => void;

  constructor(initialSettings: FluxSettings, onPositionSaved?: (x: number, y: number) => void,
    private readonly onWindowTrace?: (event: Pick<TraceEvent, "category" | "level" | "stage" | "detail" | "meta">) => void) {
    this.settings = initialSettings;
    this.onPositionSaved = onPositionSaved;
    if (typeof initialSettings.windowX === "number" && typeof initialSettings.windowY === "number") {
      this.anchorPos = { x: initialSettings.windowX, y: initialSettings.windowY };
    }
  }

  private rendererTarget(hash?: string): { url?: string; file?: string; hash?: string } {
    const devUrl = app.isPackaged ? undefined : process.env.FLUX_DEV_URL;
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

  private computeLayout(): HudLayout {
    const display = this.anchorPos
      ? screen.getDisplayNearestPoint({ x: this.anchorPos.x + BAR_WIDTH / 2, y: this.anchorPos.y + BAR_HEIGHT / 2 })
      : screen.getPrimaryDisplay();
    return layoutHud(display.workArea, this.anchorPos, this.expanded);
  }

  private applyLayout(): void {
    if (!this.hud || this.hud.isDestroyed()) return;
    const previous = this.layout;
    this.layout = this.computeLayout();
    this.hud.setBounds(this.layout.bounds, false);
    // Dragging normally changes only screen coordinates.
    if (previous.below !== this.layout.below || previous.dock.x !== this.layout.dock.x ||
        previous.bounds.height !== this.layout.bounds.height || previous.bounds.width !== this.layout.bounds.width) {
      this.applyHudShape("resize");
      this.sendHudLayout();
    }
  }

  sendHudLayout(): void {
    if (this.hud && !this.hud.isDestroyed()) this.hud.webContents.send("flux:hud-layout", this.layout);
  }

  setDockRevealed(revealed: boolean): void {
    if (this.dockRevealed === revealed) return;
    this.dockRevealed = revealed;
    this.applyHudShape("reveal");
  }

  private applyHudShape(reason: string): void {
    if (process.platform !== "win32" || !this.hud || this.hud.isDestroyed()) return;
    const { bounds, dock, panel } = this.layout;
    const bar = barBounds(this.layout);
    // Leave the invisible area above the bar available to other apps.
    const rects: Rectangle[] = [this.dockRevealed ? dock : {
      ...bar, x: bar.x - bounds.x, y: bar.y - bounds.y,
    }];
    if (panel) {
      const radius = 18;
      for (let y = 0; y < panel.height; y++) {
        const distance = Math.max(0, radius - Math.min(y + 0.5, panel.height - y - 0.5));
        const inset = Math.max(0, Math.floor(radius - Math.sqrt(radius * radius - distance * distance)) - 1);
        rects.push({ x: panel.x + inset, y: panel.y + y, width: panel.width - inset * 2, height: 1 });
      }
    }
    try {
      this.hud.setShape(rects);
      if (reason !== "resize" && reason !== "reveal") this.onWindowTrace?.({
        category: "IPC", level: "info", stage: "hud_shape", detail: `HUD native shape applied (${reason})`,
        meta: { width: bounds.width, height: bounds.height, expanded: this.expanded },
      });
    } catch (error) {
      this.onWindowTrace?.({ category: "ERROR", level: "error", stage: "hud_shape",
        detail: `HUD shape failed: ${String(error)}`, meta: { reason, width: bounds.width, height: bounds.height } });
    }
  }

  createAll(): void {
    const preload = path.resolve(__dirname, "preload.cjs");
    this.layout = this.computeLayout();
    const initial = this.layout.bounds;

    this.hud = new BrowserWindow({
      x: initial.x,
      y: initial.y,
      width: initial.width,
      height: initial.height,
      minWidth: 1,
      minHeight: 1,
      title: "",
      frame: false,
      thickFrame: false,
      transparent: true,
      resizable: false,
      maximizable: false,
      minimizable: false,
      fullscreenable: false,
      hasShadow: false,
      roundedCorners: false,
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

    this.hud.setMenuBarVisibility(false);
    this.hud.setMenu(null);
    this.applyHudShape("created");
    this.hud.on("blur", () => this.applyHudShape("blur"));
    this.hud.on("focus", () => this.applyHudShape("focus"));

    if (this.settings.alwaysOnTop) {
      this.hud.setAlwaysOnTop(true, "pop-up-menu");
    }

    this.hud.once("ready-to-show", () => {
      if (!this.hud || this.hud.isDestroyed()) return;
      this.applyLayout();
      this.hud.show();
      if (this.settings.alwaysOnTop) {
        this.hud.moveTop();
      }
    });

    // Native dragging of the chat header moves the whole window.
    this.hud.on("moved", () => {
      if (!this.hud || this.hud.isDestroyed()) return;
      const bounds = this.hud.getBounds();
      // Windows may round a programmatic move by one DIP at fractional scales.
      if (Math.abs(bounds.x - this.layout.bounds.x) <= 1 && Math.abs(bounds.y - this.layout.bounds.y) <= 1) return;
      const bar = barBounds({ ...this.layout, bounds });
      this.anchorPos = { x: bar.x, y: bar.y };
      this.applyLayout();
      this.persistPosition();
    });

    this.loadPage(this.hud);

    // Full-screen transparent click-through overlay for Screen Aura & future Phase 2 visual guidance.
    const primary = screen.getPrimaryDisplay().bounds;
    this.aura = new BrowserWindow({
      x: primary.x,
      y: primary.y,
      width: primary.width,
      height: primary.height,
      title: "",
      frame: false,
      thickFrame: false,
      transparent: true,
      resizable: false,
      movable: false,
      focusable: false,
      skipTaskbar: true,
      hasShadow: false,
      roundedCorners: false,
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

    this.aura.setMenuBarVisibility(false);
    this.aura.setMenu(null);

    this.aura.setAlwaysOnTop(true, "floating");
    this.aura.setIgnoreMouseEvents(true, { forward: true });
    this.loadPage(this.aura, "aura");

    screen.on("display-removed", () => this.repositionHud());
    screen.on("display-metrics-changed", () => {
      this.repositionHud();
      this.repositionAura();
    });
  }

  updateSettings(settings: FluxSettings): void {
    const alwaysOnTopChanged = this.settings.alwaysOnTop !== settings.alwaysOnTop;
    this.settings = settings;
    if (alwaysOnTopChanged && this.hud && !this.hud.isDestroyed()) {
      this.hud.setAlwaysOnTop(settings.alwaysOnTop, settings.alwaysOnTop ? "pop-up-menu" : "normal");
      if (!this.hud.isVisible()) {
        this.hud.showInactive();
      }
      if (settings.alwaysOnTop) {
        this.hud.moveTop();
      }
    }
  }

  ensureVisible(focus = false): void {
    if (!this.hud || this.hud.isDestroyed()) return;
    if (this.hud.isMinimized()) {
      this.hud.restore();
    }
    this.repositionHud();
    if (focus) {
      this.hud.show();
      this.hud.focus();
    } else if (!this.hud.isVisible()) {
      this.hud.showInactive();
    }
    if (this.settings.alwaysOnTop) {
      this.hud.moveTop();
    }
  }

  resetPositionAndShow(): void {
    if (!this.hud || this.hud.isDestroyed()) return;
    this.anchorPos = null;
    this.applyLayout();
    this.persistPosition();
    if (this.hud.isMinimized()) this.hud.restore();
    this.hud.show();
    this.hud.moveTop();
  }

  setExpanded(expanded: boolean, focus = false): void {
    if (!this.hud || this.hud.isDestroyed()) return;
    this.expanded = expanded;
    this.ensureVisible(expanded && focus);
    if (expanded && focus) this.hud.webContents.send("flux:focus-composer");
  }

  isExpanded(): boolean {
    return this.expanded;
  }

  moveWindowBy(dx: number, dy: number): void {
    if (!this.hud || this.hud.isDestroyed()) return;
    const bar = barBounds(this.layout);
    this.anchorPos = { x: Math.round(bar.x + dx), y: Math.round(bar.y + dy) };
    this.applyLayout();
    this.persistPosition();
  }

  private persistPosition(): void {
    const { x, y } = barBounds(this.layout);
    this.anchorPos = { x, y };
    this.onPositionSaved?.(x, y);
  }

  nudgeVertical(deltaPx: number): number {
    this.moveWindowBy(0, deltaPx);
    return this.settings.verticalRatio;
  }

  repositionHud(): void {
    this.applyLayout();
  }

  repositionAura(): void {
    if (!this.aura || this.aura.isDestroyed()) return;
    const bounds = screen.getPrimaryDisplay().bounds;
    this.aura.setBounds(bounds, false);
  }

  setAuraVisible(visible: boolean): void {
    if (!this.aura || this.aura.isDestroyed()) return;
    if (this.auraVisible === visible) return;
    this.auraVisible = visible;
    if (visible) {
      this.repositionAura();
      this.aura.showInactive();
      this.aura.setIgnoreMouseEvents(true, { forward: true });
      if (this.hud && !this.hud.isDestroyed() && this.hud.isVisible()) {
        this.hud.moveTop();
      }
    } else {
      this.aura.hide();
    }
  }

  openMonitorWindow(): void {
    if (this.monitor && !this.monitor.isDestroyed()) {
      if (this.monitor.isMinimized()) {
        this.monitor.restore();
      }
      this.monitor.show();
      this.monitor.focus();
      return;
    }

    const preload = path.resolve(__dirname, "monitorPreload.cjs");
    this.monitor = new BrowserWindow({
      width: 920,
      height: 660,
      minWidth: 560,
      minHeight: 420,
      title: "FLUX — Live Activity Monitor",
      backgroundColor: "#0B0B0D",
      autoHideMenuBar: true,
      show: false,
      webPreferences: {
        preload,
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: false,
      },
    });

    this.monitor.setMenuBarVisibility(false);

    this.monitor.once("ready-to-show", () => {
      if (!this.monitor || this.monitor.isDestroyed()) return;
      this.monitor.show();
      this.monitor.focus();
    });

    this.monitor.on("closed", () => {
      this.monitor = null;
    });

    const devUrl = app.isPackaged ? undefined : process.env.FLUX_DEV_URL;
    if (devUrl) {
      void this.monitor.loadURL(`${devUrl.replace(/\/+$/, "")}/monitor.html`);
    } else {
      void this.monitor.loadFile(path.resolve(__dirname, "../dist/monitor.html"));
    }
  }

  openWelcomeWindow(): void {
    if (this.welcome && !this.welcome.isDestroyed()) {
      if (this.welcome.isMinimized()) {
        this.welcome.restore();
      }
      this.welcome.show();
      this.welcome.focus();
      return;
    }

    const preload = path.resolve(__dirname, "preload.cjs");
    const work = screen.getPrimaryDisplay().workArea;
    const width = Math.min(720, work.width - 32);
    const height = Math.min(548, work.height - 32);
    const x = work.x + Math.round((work.width - width) / 2);
    const y = work.y + Math.round((work.height - height) / 2);

    this.welcome = new BrowserWindow({
      x,
      y,
      width,
      height,
      minWidth: 600,
      minHeight: 460,
      title: "Welcome to FLUX",
      frame: false,
      resizable: false,
      maximizable: false,
      fullscreenable: false,
      backgroundColor: "#090A0F",
      autoHideMenuBar: true,
      show: false,
      webPreferences: {
        preload,
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: false,
      },
    });

    this.welcome.setMenuBarVisibility(false);
    this.welcome.setMenu(null);

    this.welcome.once("ready-to-show", () => {
      if (!this.welcome || this.welcome.isDestroyed()) return;
      this.welcome.show();
      this.welcome.focus();
    });

    this.welcome.on("closed", () => {
      this.welcome = null;
    });

    this.loadPage(this.welcome, "welcome");
  }

  closeWelcomeWindow(): void {
    if (this.welcome && !this.welcome.isDestroyed()) {
      this.welcome.close();
      this.welcome = null;
    }
  }

  sendToMonitor(channel: string, payload: unknown): void {
    if (this.monitor && !this.monitor.isDestroyed()) {
      this.monitor.webContents.send(channel, payload);
    }
  }

  broadcast(channel: string, payload: unknown): void {
    if (this.hud && !this.hud.isDestroyed()) {
      this.hud.webContents.send(channel, payload);
    }
    if (this.aura && !this.aura.isDestroyed()) {
      this.aura.webContents.send(channel, payload);
    }
    if (this.welcome && !this.welcome.isDestroyed()) {
      this.welcome.webContents.send(channel, payload);
    }
  }

  closeAll(): void {
    if (this.welcome && !this.welcome.isDestroyed()) {
      this.welcome.destroy();
      this.welcome = null;
    }
    if (this.monitor && !this.monitor.isDestroyed()) {
      this.monitor.destroy();
      this.monitor = null;
    }
    if (this.aura && !this.aura.isDestroyed()) {
      this.aura.destroy();
    }
    if (this.hud && !this.hud.isDestroyed()) {
      this.hud.destroy();
    }
  }
}
