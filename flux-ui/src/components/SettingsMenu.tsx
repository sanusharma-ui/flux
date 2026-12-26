import { useEffect, useRef, useState } from "react";
import type { AuraTheme, FluxSettings, UpdateState } from "../shared/types";

const AURA_SWATCHES: { id: AuraTheme; label: string; bg: string }[] = [
  { id: "amber", label: "Amber Ember", bg: "linear-gradient(135deg, #FFB020, #FF6B2B)" },
  { id: "electric", label: "Electric Blue", bg: "linear-gradient(135deg, #38BDF8, #2563EB)" },
  { id: "neon", label: "Neon Cyber", bg: "linear-gradient(135deg, #FF2E93, #00F5D4)" },
  { id: "aurora", label: "Northern Aurora", bg: "linear-gradient(135deg, #10B981, #06B6D4, #A855F7)" },
  { id: "prism", label: "Rainbow Prism", bg: "conic-gradient(#FFB020, #FF2E93, #8B5CF6, #38BDF8, #10B981, #FFB020)" },
  { id: "crimson", label: "Crimson Pulse", bg: "linear-gradient(135deg, #FF4D4D, #EC4899)" },
];

interface SettingsMenuProps {
  settings: FluxSettings;
  updateState: UpdateState;
  auraPreview: boolean;
  connected: boolean;
  hasMessages: boolean;
  onToggleAura: () => void;
  onUpdateSettings: (patch: Partial<FluxSettings>) => void;
  onOpenApiKeys: () => void;
  onOpenMonitor: () => void;
  onOpenWelcome?: () => void;
  onOpenBackendSettings: () => void;
  onCheckForUpdates: () => void;
  onInstallUpdate: () => void;
  onClearMessages: () => void;
  onQuit: () => void;
  onClose: () => void;
}

export function SettingsMenu({
  settings,
  updateState,
  auraPreview,
  connected,
  hasMessages,
  onToggleAura,
  onUpdateSettings,
  onOpenApiKeys,
  onOpenMonitor,
  onOpenWelcome,
  onOpenBackendSettings,
  onCheckForUpdates,
  onInstallUpdate,
  onClearMessages,
  onQuit,
  onClose,
}: SettingsMenuProps) {
  const [confirmQuit, setConfirmQuit] = useState(false);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (!menuRef.current || !target) return;
      if (menuRef.current.contains(target)) return;
      // The gear and HUD buttons handle menu dismissal in their own click handlers.
      if ((target as HTMLElement).closest?.("[data-settings-trigger='true']")) return;
      onClose();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        onClose();
      }
    };
    window.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("keydown", onKeyDown, true);
    return () => {
      window.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown, true);
    };
  }, [onClose]);

  useEffect(() => {
    if (!confirmQuit) return;
    const timer = window.setTimeout(() => setConfirmQuit(false), 3000);
    return () => window.clearTimeout(timer);
  }, [confirmQuit]);

  return (
    <div ref={menuRef} className="settings-dropdown" role="menu" aria-label="FLUX Settings">
      <button
        type="button"
        role="menuitemcheckbox"
        aria-checked={auraPreview}
        className="menu-row"
        onClick={onToggleAura}
      >
        <span className="menu-row-label">Screen Aura</span>
        <span className={`menu-pill ${auraPreview ? "is-on" : ""}`}>
          {auraPreview ? "ON" : "OFF"}
        </span>
      </button>

      <div className="aura-picker-wrap">
        <div className="aura-picker-meta">
          <span className="aura-picker-kicker">HUD &amp; Aura Theme</span>
          <span className="aura-picker-active">
            {AURA_SWATCHES.find((s) => s.id === settings.auraTheme)?.label ?? "Amber Ember"}
          </span>
        </div>
        <div className="aura-picker" role="group" aria-label="HUD and Screen Aura theme">
          {AURA_SWATCHES.map((swatch) => {
            const selected = settings.auraTheme === swatch.id;
            return (
              <button
                key={swatch.id}
                type="button"
                className={`aura-swatch ${selected ? "is-selected" : ""}`}
                style={{ background: swatch.bg }}
                title={`Theme: ${swatch.label}`}
                aria-label={`Select ${swatch.label} theme`}
                aria-pressed={selected}
                onClick={() => onUpdateSettings({ auraTheme: swatch.id, screenAuraEnabled: true })}
              />
            );
          })}
        </div>
      </div>

      <button
        type="button"
        role="menuitemcheckbox"
        aria-checked={settings.alwaysOnTop}
        className="menu-row"
        onClick={() => onUpdateSettings({ alwaysOnTop: !settings.alwaysOnTop })}
      >
        <span className="menu-row-label">Always on Top</span>
        <span className={`menu-pill ${settings.alwaysOnTop ? "is-on" : ""}`}>
          {settings.alwaysOnTop ? "ON" : "OFF"}
        </span>
      </button>

      <button
        type="button"
        role="menuitemcheckbox"
        aria-checked={settings.voiceReplies}
        className="menu-row"
        onClick={() => onUpdateSettings({ voiceReplies: !settings.voiceReplies })}
      >
        <span className="menu-row-label">Voice Replies</span>
        <span className={`menu-pill ${settings.voiceReplies ? "is-on" : ""}`}>
          {settings.voiceReplies ? "ON" : "OFF"}
        </span>
      </button>

      <button
        type="button"
        role="menuitemcheckbox"
        aria-checked={settings.soundCues}
        className="menu-row"
        onClick={() => onUpdateSettings({ soundCues: !settings.soundCues })}
      >
        <span className="menu-row-label">Sound Cues</span>
        <span className={`menu-pill ${settings.soundCues ? "is-on" : ""}`}>
          {settings.soundCues ? "ON" : "OFF"}
        </span>
      </button>

      <div className="menu-sep" role="separator" />

      <button
        type="button"
        role="menuitem"
        className="menu-row"
        onClick={() => {
          onOpenApiKeys();
          onClose();
        }}
      >
        <span className="menu-row-label">API Keys &amp; Safety</span>
        <span className="menu-pill is-on">SETUP</span>
      </button>

      <button
        type="button"
        role="menuitem"
        className="menu-row"
        onClick={() => {
          onOpenMonitor();
          onClose();
        }}
      >
        <span className="menu-row-label">Activity Monitor</span>
        <span className="menu-pill">LOG</span>
      </button>

      {onOpenWelcome && (
        <button
          type="button"
          role="menuitem"
          className="menu-row"
          onClick={() => {
            onOpenWelcome();
            onClose();
          }}
        >
          <span className="menu-row-label">Welcome Guide</span>
          <span className="menu-pill">TOUR</span>
        </button>
      )}

      <button
        type="button"
        role="menuitem"
        className="menu-row"
        disabled={!connected}
        onClick={() => {
          onOpenBackendSettings();
          onClose();
        }}
      >
        <span className="menu-row-label">Telegram Settings...</span>
      </button>

      <button
        type="button"
        role="menuitem"
        className="menu-row"
        disabled={!hasMessages}
        onClick={() => {
          onClearMessages();
          onClose();
        }}
      >
        <span className="menu-row-label">Clear Chat</span>
      </button>

      <button
        type="button"
        role="menuitem"
        className="menu-row"
        disabled={
          !updateState.supported ||
          updateState.status === "checking" ||
          updateState.status === "available" ||
          updateState.status === "downloading"
        }
        title={updateState.error || `FLUX v${updateState.currentVersion}`}
        onClick={() => {
          if (updateState.status === "downloaded") {
            onInstallUpdate();
          } else {
            onCheckForUpdates();
          }
          onClose();
        }}
      >
        <span className="menu-row-label">
          {updateState.status === "downloaded"
            ? `Restart & Update (v${updateState.availableVersion ?? "new"})`
            : `Updates · v${updateState.currentVersion}`}
        </span>
        <span className={`menu-pill ${updateState.status === "downloaded" ? "is-on" : ""}`}>
          {!updateState.supported
            ? "DEV"
            : updateState.status === "downloaded"
              ? "READY"
              : updateState.status === "downloading"
                ? `${updateState.progress ?? 0}%`
                : updateState.status === "checking" || updateState.status === "available"
                  ? "..."
                  : updateState.status === "up-to-date"
                    ? "LATEST"
                    : "CHECK"}
        </span>
      </button>

      <div className="menu-sep" role="separator" />

      <button
        type="button"
        role="menuitem"
        className={`menu-row menu-row--danger ${confirmQuit ? "is-confirm" : ""}`}
        onClick={() => {
          if (confirmQuit) onQuit();
          else setConfirmQuit(true);
        }}
      >
        <span className="menu-row-label">{confirmQuit ? "Click again to Quit FLUX" : "Quit FLUX"}</span>
      </button>
    </div>
  );
}
