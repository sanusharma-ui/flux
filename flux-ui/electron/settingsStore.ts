import { app } from "electron";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import type { AuraTheme, FluxSettings } from "../src/shared/types";

const VALID_AURA_THEMES = new Set<AuraTheme>(["amber", "electric", "neon", "aurora", "prism", "crimson"]);

export const DEFAULT_SETTINGS: FluxSettings = {
  dockEdge: "right",
  alwaysOnTop: true,
  screenAuraEnabled: true,
  auraTheme: "amber",
  voiceReplies: false,
  soundCues: true,
  verticalRatio: 0.5,
  onboardingComplete: false,
};

export class SettingsStore {
  private filePath: string;
  private current: FluxSettings;

  constructor() {
    const dir = app.getPath("userData");
    this.filePath = path.join(dir, "flux-settings.json");
    this.current = this.load();
  }

  private load(): FluxSettings {
    try {
      if (!existsSync(this.filePath)) return { ...DEFAULT_SETTINGS };
      const raw = JSON.parse(readFileSync(this.filePath, "utf-8")) as Partial<FluxSettings>;
      return this.sanitize(raw);
    } catch {
      return { ...DEFAULT_SETTINGS };
    }
  }

  private sanitize(raw: Partial<FluxSettings>): FluxSettings {
    const ratio = typeof raw.verticalRatio === "number" && Number.isFinite(raw.verticalRatio)
      ? Math.min(0.9, Math.max(0.1, raw.verticalRatio))
      : DEFAULT_SETTINGS.verticalRatio;
    const windowX = typeof raw.windowX === "number" && Number.isFinite(raw.windowX)
      ? Math.round(raw.windowX)
      : undefined;
    const windowY = typeof raw.windowY === "number" && Number.isFinite(raw.windowY)
      ? Math.round(raw.windowY)
      : undefined;
    const auraTheme =
      typeof raw.auraTheme === "string" && VALID_AURA_THEMES.has(raw.auraTheme as AuraTheme)
        ? (raw.auraTheme as AuraTheme)
        : DEFAULT_SETTINGS.auraTheme;
    return {
      dockEdge: raw.dockEdge === "left" ? "left" : "right",
      alwaysOnTop: typeof raw.alwaysOnTop === "boolean" ? raw.alwaysOnTop : DEFAULT_SETTINGS.alwaysOnTop,
      screenAuraEnabled: typeof raw.screenAuraEnabled === "boolean" ? raw.screenAuraEnabled : DEFAULT_SETTINGS.screenAuraEnabled,
      auraTheme,
      voiceReplies: typeof raw.voiceReplies === "boolean" ? raw.voiceReplies : DEFAULT_SETTINGS.voiceReplies,
      soundCues: typeof raw.soundCues === "boolean" ? raw.soundCues : DEFAULT_SETTINGS.soundCues,
      verticalRatio: ratio,
      onboardingComplete:
        typeof raw.onboardingComplete === "boolean" ? raw.onboardingComplete : DEFAULT_SETTINGS.onboardingComplete,
      windowX,
      windowY,
    };
  }

  get(): FluxSettings {
    return { ...this.current };
  }

  update(patch: Partial<FluxSettings>): FluxSettings {
    this.current = this.sanitize({ ...this.current, ...patch });
    try {
      mkdirSync(path.dirname(this.filePath), { recursive: true });
      writeFileSync(this.filePath, JSON.stringify(this.current, null, 2), "utf-8");
    } catch {
      // Ignore disk write failure; keep in-memory state active.
    }
    return this.get();
  }
}
