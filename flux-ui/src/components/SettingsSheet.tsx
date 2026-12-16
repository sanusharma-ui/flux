import type { DockEdge, FluxSettings } from "../shared/types";

interface SettingsSheetProps {
  settings: FluxSettings;
  onUpdate: (patch: Partial<FluxSettings>) => void;
  onOpenBackendSettings: () => void;
  onTerminate: () => void;
  onClose: () => void;
}

export function SettingsSheet({
  settings,
  onUpdate,
  onOpenBackendSettings,
  onTerminate,
  onClose,
}: SettingsSheetProps) {
  const setEdge = (dockEdge: DockEdge) => onUpdate({ dockEdge });

  return (
    <section className="settings-sheet" aria-label="FLUX Control Settings">
      <div className="settings-sheet-header">
        <span className="settings-sheet-title">HUD &amp; Control Settings</span>
        <button type="button" className="chip-btn" onClick={onClose}>
          Done
        </button>
      </div>

      <div className="settings-row">
        <div className="settings-meta">
          <span className="settings-label">Screen Edge Snap</span>
          <span className="settings-sub">Pin FLUX flush to left or right edge</span>
        </div>
        <div className="segmented">
          <button
            type="button"
            className={`seg-btn ${settings.dockEdge === "left" ? "is-selected" : ""}`}
            onClick={() => setEdge("left")}
          >
            Left
          </button>
          <button
            type="button"
            className={`seg-btn ${settings.dockEdge === "right" ? "is-selected" : ""}`}
            onClick={() => setEdge("right")}
          >
            Right
          </button>
        </div>
      </div>

      <label className="settings-row settings-toggle-row">
        <div className="settings-meta">
          <span className="settings-label">Always on Top</span>
          <span className="settings-sub">Keep edge dock visible over apps</span>
        </div>
        <input
          type="checkbox"
          className="flux-switch"
          checked={settings.alwaysOnTop}
          onChange={(e) => onUpdate({ alwaysOnTop: e.target.checked })}
        />
      </label>

      <label className="settings-row settings-toggle-row">
        <div className="settings-meta">
          <span className="settings-label">Active Screen Aura</span>
          <span className="settings-sub">Amber perimeter glow when FLUX is active</span>
        </div>
        <input
          type="checkbox"
          className="flux-switch"
          checked={settings.screenAuraEnabled}
          onChange={(e) => onUpdate({ screenAuraEnabled: e.target.checked })}
        />
      </label>

      <label className="settings-row settings-toggle-row">
        <div className="settings-meta">
          <span className="settings-label">Spoken Voice Replies</span>
          <span className="settings-sub">Read assistant responses aloud</span>
        </div>
        <input
          type="checkbox"
          className="flux-switch"
          checked={settings.voiceReplies}
          onChange={(e) => onUpdate({ voiceReplies: e.target.checked })}
        />
      </label>

      <label className="settings-row settings-toggle-row">
        <div className="settings-meta">
          <span className="settings-label">UI Sound Cues</span>
          <span className="settings-sub">Subtle acoustic feedback on controls</span>
        </div>
        <input
          type="checkbox"
          className="flux-switch"
          checked={settings.soundCues}
          onChange={(e) => onUpdate({ soundCues: e.target.checked })}
        />
      </label>

      <div className="hotkey-box">
        <div className="hotkey-item">
          <kbd>Ctrl + Space</kbd>
          <span>Expand / Collapse HUD</span>
        </div>
        <div className="hotkey-item">
          <kbd>Ctrl + Shift + X</kbd>
          <span>Emergency Stop / Pause</span>
        </div>
      </div>

      <div className="settings-footer-actions">
        <button type="button" className="btn-secondary" onClick={onOpenBackendSettings}>
          API Keys &amp; Backend Settings...
        </button>
        <button type="button" className="btn-danger" onClick={onTerminate}>
          Terminate FLUX Completely
        </button>
      </div>
    </section>
  );
}
