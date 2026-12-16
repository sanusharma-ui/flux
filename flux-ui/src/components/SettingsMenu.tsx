import { useEffect, useRef, useState } from "react";
import type { FluxSettings } from "../shared/types";

interface SettingsMenuProps {
  settings: FluxSettings;
  auraPreview: boolean;
  connected: boolean;
  hasMessages: boolean;
  onToggleAura: () => void;
  onUpdateSettings: (patch: Partial<FluxSettings>) => void;
  onOpenBackendSettings: () => void;
  onClearMessages: () => void;
  onQuit: () => void;
  onClose: () => void;
}

export function SettingsMenu({
  settings,
  auraPreview,
  connected,
  hasMessages,
  onToggleAura,
  onUpdateSettings,
  onOpenBackendSettings,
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
      // Ignore clicks on the gear button itself (it toggles cleanly).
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
        disabled={!connected}
        onClick={() => {
          onOpenBackendSettings();
          onClose();
        }}
      >
        <span className="menu-row-label">Backend API Settings...</span>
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
