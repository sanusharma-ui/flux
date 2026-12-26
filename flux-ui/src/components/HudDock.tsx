import { useLayoutEffect, useRef, useState } from "react";
import { BAR_HEIGHT, type HudLayout } from "../shared/hudLayout";
import type { FluxSnapshot } from "../shared/types";
import { VoiceAurora } from "./VoiceAurora";

interface HudDockProps {
  layout: HudLayout;
  snapshot: FluxSnapshot;
  settingsOpen: boolean;
  keysOpen: boolean;
  onChat: () => void;
  onSettings: () => void;
  onMute: () => void;
  onMoveBy: (dx: number, dy: number) => void;
}

export function HudDock({ layout, snapshot, settingsOpen, keysOpen, onChat, onSettings, onMute, onMoveBy }: HudDockProps) {
  const { liveActive, liveMuted, paused, connected, status, expanded } = snapshot;
  const { dock, below } = layout;
  const [hovered, setHovered] = useState(false);
  const [keyboard, setKeyboard] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const listening = connected && !paused && !liveMuted && (liveActive || status === "listening");
  const showControls = hovered || keyboard;
  const revealed = showControls || speaking;
  const muteLabel = !liveActive ? "Microphone mute available in Live Mode"
    : liveMuted ? "Unmute Live microphone" : "Mute Live microphone";
  const chatLabel = expanded && !settingsOpen && !keysOpen ? "Close chat" : "Open chat";

  useLayoutEffect(() => {
    window.fluxApi?.setDockRevealed(revealed);
  }, [revealed]);

  const drag = useRef({ x: 0, y: 0, moved: false });
  const handlePointerDown = (event: React.PointerEvent<HTMLButtonElement>) => {
    if (event.button !== 0) return;
    drag.current = { x: event.screenX, y: event.screenY, moved: false };
    event.currentTarget.setPointerCapture(event.pointerId);
  };

  const handlePointerMove = (event: React.PointerEvent<HTMLButtonElement>) => {
    if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
    const dx = event.screenX - drag.current.x;
    const dy = event.screenY - drag.current.y;
    if (!drag.current.moved && Math.hypot(dx, dy) <= 4) return;
    drag.current = { x: event.screenX, y: event.screenY, moved: true };
    if (dx || dy) onMoveBy(dx, dy);
  };

  return (
    <div
      className="hud-dock"
      style={{ left: dock.x, top: dock.y, width: dock.width, height: dock.height }}
      data-below={below}
      data-controls={showControls}
      data-muted={liveMuted}
      onPointerLeave={() => setHovered(false)}
      onFocus={(event) => setKeyboard(event.target.matches(":focus-visible"))}
      onBlur={() => setKeyboard(false)}
      onPointerDown={() => setKeyboard(false)}
    >
      <VoiceAurora enabled={listening} onActivity={setSpeaking} />
      <button
        className="hud-bar"
        style={{ height: BAR_HEIGHT }}
        type="button"
        aria-label={`FLUX ${liveActive ? liveMuted ? "muted" : "live" : status}. Drag to move, click to toggle chat`}
        data-settings-trigger="true"
        aria-expanded={expanded}
        onPointerEnter={() => setHovered(true)}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onClick={(event) => { if (!event.detail || !drag.current.moved) onChat(); }}
      />
      <div className="hud-actions" role="group" aria-label="HUD controls">
        <button
          type="button" className="hud-action hud-mic" title={muteLabel} aria-label={muteLabel}
          aria-pressed={liveMuted} disabled={!liveActive || paused || !connected} onClick={onMute}
        >
          <svg viewBox="0 0 24 24" aria-hidden="true">
            {liveMuted ? <path d="M9 5a3 3 0 0 1 6 0v5M9 9v2a3 3 0 0 0 4.4 2.65M5 10v1a7 7 0 0 0 11.6 5.25M19 12v-2M3 3l18 18" />
              : <><rect x="9" y="2" width="6" height="12" rx="3" /><path d="M5 10v1a7 7 0 0 0 14 0v-1" /></>}
            <path d="M12 18v4m-4 0h8" />
          </svg>
        </button>
        <button type="button" className="hud-action" title={chatLabel} aria-label={chatLabel}
          data-settings-trigger="true" aria-expanded={expanded} onClick={onChat}>
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M8 18l-5 3V7a4 4 0 0 1 4-4h10a4 4 0 0 1 4 4v7a4 4 0 0 1-4 4zM8 9h8m-8 4h5" />
          </svg>
        </button>
        <button type="button" className="hud-action" title="Settings" aria-label="HUD settings"
          data-settings-trigger="true" aria-expanded={settingsOpen} aria-haspopup="menu" onClick={onSettings}>
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path d="M10 2h4l.6 2.6 2 .9 2.3-1.3 2 3.5-1.9 1.8v1l.1 2.3 2 1.8-2.1 3.6-2.5-.8-1.9 1.2L14 22h-4l-.6-3.4-1.9-1.2-2.5.8-2.1-3.6 2-1.8.1-3.3-1.9-1.8 2-3.5 2.3 1.3 2-.9z" />
            <circle cx="12" cy="11.6" r="3.2" />
          </svg>
        </button>
      </div>
    </div>
  );
}
