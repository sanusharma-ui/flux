import { app, BrowserWindow, screen, type Rectangle } from "electron";
import path from "node:path";
import type { FluxSettings, TraceEvent } from "../src/shared/types";

// 16px transparent shadow padding on every side (+32px total) so corners & shadow never clip.
const PAD = 16;
const ORB_PANEL_SIZE = 56;
const EXPANDED_PANEL_WIDTH = 350;
const EXPANDED_PANEL_HEIGHT = 480;

const COLLAPSED_W = ORB_PANEL_SIZE + PAD * 2; // 88
const COLLAPSED_H = ORB_PANEL_SIZE + PAD * 2; // 88
const EXPANDED_W = EXPANDED_PANEL_WIDTH + PAD * 2; // 382
const EXPANDED_H = EXPANDED_PANEL_HEIGHT + PAD * 2; // 512

const RESIZE_DURATION_MS = 175;

function easeOutCubic(t: number): number {
  return 1 - Math.pow(1 - t, 3);
}

export class WindowManager {
  public hud: BrowserWindow | null = null;
  public aura: BrowserWindow | null = null;
  public monitor: BrowserWindow | null = null;
  private expanded = false;
  private settings: FluxSettings;
  private anchorPos: { x: number; y: number } | null = null;
  private resizeTimer: ReturnType<typeof setInterval> | null = null;
  private isAnimatingBounds = false;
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

  private getWorkAreaFor(point?: { x: number; y: number }): Rectangle {
    if (point) {
      return screen.getDisplayNearestPoint(point).workArea;
    }
    return screen.getPrimaryDisplay().workArea;
  }

  private clampBounds(bounds: Rectangle): Rectangle {
    const work = this.getWorkAreaFor({
      x: bounds.x + Math.round(bounds.width / 2),
      y: bounds.y + Math.round(bounds.height / 2),
    });
    const width = Math.min(bounds.width, work.width);
    const height = Math.min(bounds.height, work.height);
    const maxX = work.x + work.width - width;
    const maxY = work.y + work.height - height;
    return {
      x: Math.round(Math.min(maxX, Math.max(work.x, bounds.x))),
      y: Math.round(Math.min(maxY, Math.max(work.y, bounds.y))),
      width: Math.round(width),
      height: Math.round(height),
    };
  }

  private defaultCollapsedBounds(): Rectangle {
    const work = screen.getPrimaryDisplay().workArea;
    if (this.anchorPos) {
      return this.clampBounds({
        x: this.anchorPos.x,
        y: this.anchorPos.y,
        width: COLLAPSED_W,
        height: COLLAPSED_H,
      });
    }
    const x = work.x + work.width - COLLAPSED_W - 8;
    const y = work.y + Math.round((work.height - COLLAPSED_H) * 0.5);
    return this.clampBounds({ x, y, width: COLLAPSED_W, height: COLLAPSED_H });
  }

  private computeExpandedBounds(): Rectangle {
    const current = this.hud && !this.hud.isDestroyed() ? this.hud.getBounds() : this.defaultCollapsedBounds();
    const work = this.getWorkAreaFor({
      x: current.x + Math.round(current.width / 2),
      y: current.y + Math.round(current.height / 2),
    });
    const targetH = Math.min(EXPANDED_H, work.height);
    const targetW = Math.min(EXPANDED_W, work.width);

    const orbCenterX = current.x + current.width / 2;
    const onRightHalf = orbCenterX >= work.x + work.width / 2;
    const x = onRightHalf ? current.x + current.width - targetW : current.x;

    const orbCenterY = current.y + current.height / 2;
    const onBottomHalf = orbCenterY > work.y + work.height * 0.65;
    const y = onBottomHalf ? current.y + current.height - targetH : current.y;

    return this.clampBounds({ x, y, width: targetW, height: targetH });
  }

  private computeCollapsedBoundsFromCurrent(): Rectangle {
    if (this.anchorPos) {
      return this.clampBounds({
        x: this.anchorPos.x,
        y: this.anchorPos.y,
        width: COLLAPSED_W,
        height: COLLAPSED_H,
      });
    }
    const current = this.hud && !this.hud.isDestroyed() ? this.hud.getBounds() : this.defaultCollapsedBounds();
    const work = this.getWorkAreaFor({
      x: current.x + Math.round(current.width / 2),
      y: current.y + Math.round(current.height / 2),
    });
    const onRightHalf = current.x + current.width / 2 >= work.x + work.width / 2;
    const x = onRightHalf ? current.x + current.width - COLLAPSED_W : current.x;
    return this.clampBounds({ x, y: current.y, width: COLLAPSED_W, height: COLLAPSED_H });
  }

  private animateBounds(target: Rectangle, onComplete?: () => void): void {
    if (!this.hud || this.hud.isDestroyed()) return;
    if (this.resizeTimer) {
      clearInterval(this.resizeTimer);
      this.resizeTimer = null;
    }

    const start = this.hud.getBounds();
    const clampedTarget = this.clampBounds(target);

    if (
      start.x === clampedTarget.x &&
      start.y === clampedTarget.y &&
      start.width === clampedTarget.width &&
      start.height === clampedTarget.height
    ) {
      onComplete?.();
      return;
    }

    this.isAnimatingBounds = true;
    const startTime = Date.now();

    this.resizeTimer = setInterval(() => {
      if (!this.hud || this.hud.isDestroyed()) {
        if (this.resizeTimer) clearInterval(this.resizeTimer);
        this.resizeTimer = null;
        this.isAnimatingBounds = false;
        return;
      }

      const progress = Math.min(1, (Date.now() - startTime) / RESIZE_DURATION_MS);
      const eased = easeOutCubic(progress);

      const frame: Rectangle = {
        x: Math.round(start.x + (clampedTarget.x - start.x) * eased),
        y: Math.round(start.y + (clampedTarget.y - start.y) * eased),
        width: Math.round(start.width + (clampedTarget.width - start.width) * eased),
        height: Math.round(start.height + (clampedTarget.height - start.height) * eased),
      };

      this.hud.setBounds(frame, false);

      if (progress >= 1) {
        if (this.resizeTimer) clearInterval(this.resizeTimer);
        this.resizeTimer = null;
        this.hud.setBounds(clampedTarget, false);
        this.isAnimatingBounds = false;
        if (!this.hud.isVisible()) {
          this.hud.showInactive();
        }
        onComplete?.();
      }
    }, 16);
  }

  private saveAnchor(x: number, y: number): void {
    this.anchorPos = { x: Math.round(x), y: Math.round(y) };
    this.onPositionSaved?.(this.anchorPos.x, this.anchorPos.y);
  }

  private applyHudShape(reason: string): void {
    if (process.platform !== "win32" || !this.hud || this.hud.isDestroyed()) return;
    const { width, height } = this.hud.getBounds();
    // A native region excludes the transparent gutter where Windows can paint
    // an inactive caption strip. Keep CSS rounded edges inside the region.
    const w = Math.max(1, width - PAD * 2);
    const h = Math.max(1, height - PAD * 2);
    const radius = Math.min(this.expanded ? 18 : 28, w / 2, h / 2);
    const rects: Rectangle[] = [];
    for (let y = 0; y < h; y++) {
      const distance = Math.max(0, radius - Math.min(y + 0.5, h - y - 0.5));
      // Round outward so native clipping does not cut into CSS antialiasing.
      const inset = Math.max(0, Math.floor(radius - Math.sqrt(radius * radius - distance * distance)) - 1);
      rects.push({ x: PAD + inset, y: PAD + y, width: Math.max(1, w - inset * 2), height: 1 });
    }
    try {
      this.hud.setShape(rects);
      if (reason !== "resize") this.onWindowTrace?.({ category: "IPC", level: "info", stage: "hud_shape",
        detail: `HUD native shape applied (${reason})`, meta: { width, height, expanded: this.expanded } });
    } catch (error) {
      this.onWindowTrace?.({ category: "ERROR", level: "error", stage: "hud_shape",
        detail: `HUD shape failed: ${String(error)}`, meta: { reason, width, height } });
    }
  }

  createAll(): void {
    const preload = path.resolve(__dirname, "preload.cjs");
    const initial = this.defaultCollapsedBounds();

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
    this.hud.on("resize", () => this.applyHudShape("resize"));
    this.hud.on("blur", () => this.applyHudShape("blur"));
    this.hud.on("focus", () => this.applyHudShape("focus"));

    if (this.settings.alwaysOnTop) {
      this.hud.setAlwaysOnTop(true, "pop-up-menu");
    }

    this.hud.once("ready-to-show", () => {
      if (!this.hud || this.hud.isDestroyed()) return;
      this.hud.setBounds(this.defaultCollapsedBounds(), false);
      this.hud.show();
      if (this.settings.alwaysOnTop) {
        this.hud.moveTop();
      }
    });

    // Remember user's dragged position in expanded mode so collapse returns near where they moved it.
    this.hud.on("moved", () => {
      if (this.isAnimatingBounds || !this.hud || this.hud.isDestroyed()) return;
      const bounds = this.hud.getBounds();
      if (this.expanded) {
        const work = this.getWorkAreaFor({
          x: bounds.x + Math.round(bounds.width / 2),
          y: bounds.y + Math.round(bounds.height / 2),
        });
        const onRightHalf = bounds.x + bounds.width / 2 >= work.x + work.width / 2;
        const orbX = onRightHalf ? bounds.x + bounds.width - COLLAPSED_W : bounds.x;
        this.saveAnchor(orbX, bounds.y);
      } else {
        this.saveAnchor(bounds.x, bounds.y);
      }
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
    if (this.resizeTimer) {
      clearInterval(this.resizeTimer);
      this.resizeTimer = null;
      this.isAnimatingBounds = false;
    }
    const work = screen.getPrimaryDisplay().workArea;
    const width = this.expanded ? Math.min(EXPANDED_W, work.width) : COLLAPSED_W;
    const height = this.expanded ? Math.min(EXPANDED_H, work.height) : COLLAPSED_H;
    const x = work.x + work.width - width - 12;
    const y = work.y + Math.round((work.height - height) * 0.5);
    const bounds = this.clampBounds({ x, y, width, height });
    this.hud.setBounds(bounds, false);
    const orbX = this.expanded ? bounds.x + bounds.width - COLLAPSED_W : bounds.x;
    this.saveAnchor(orbX, bounds.y);
    if (this.hud.isMinimized()) this.hud.restore();
    this.hud.show();
    this.hud.moveTop();
  }

  setExpanded(expanded: boolean, focus = false): void {
    if (!this.hud || this.hud.isDestroyed()) return;
    if (this.expanded === expanded) {
      this.ensureVisible(expanded && focus);
      if (expanded && focus) {
        this.hud.webContents.send("flux:focus-composer");
      }
      return;
    }

    if (!this.expanded && expanded) {
      const curr = this.hud.getBounds();
      this.saveAnchor(curr.x, curr.y);
    }

    this.expanded = expanded;
    const target = expanded ? this.computeExpandedBounds() : this.computeCollapsedBoundsFromCurrent();

    this.animateBounds(target, () => {
      if (!this.hud || this.hud.isDestroyed()) return;
      if (expanded && focus) {
        this.hud.show();
        this.hud.focus();
        this.hud.webContents.send("flux:focus-composer");
      } else {
        this.ensureVisible(false);
      }
    });
  }

  isExpanded(): boolean {
    return this.expanded;
  }

  moveWindowBy(dx: number, dy: number): void {
    if (!this.hud || this.hud.isDestroyed() || this.isAnimatingBounds) return;
    const current = this.hud.getBounds();
    const next = this.clampBounds({
      x: current.x + dx,
      y: current.y + dy,
      width: current.width,
      height: current.height,
    });
    this.hud.setBounds(next, false);
    if (!this.expanded) {
      this.saveAnchor(next.x, next.y);
    }
  }

  nudgeVertical(deltaPx: number): number {
    this.moveWindowBy(0, deltaPx);
    return this.settings.verticalRatio;
  }

  repositionHud(): void {
    if (!this.hud || this.hud.isDestroyed()) return;
    const current = this.hud.getBounds();
    this.hud.setBounds(this.clampBounds(current), false);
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
      width: 760,
      height: 580,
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
  }

  closeAll(): void {
    if (this.resizeTimer) {
      clearInterval(this.resizeTimer);
      this.resizeTimer = null;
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
