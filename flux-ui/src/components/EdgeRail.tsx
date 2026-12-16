import type React from "react";
import { useRef } from "react";
import type { DockEdge, FluxStatus } from "../shared/types";
import { FluxCore } from "./FluxCore";

interface EdgeRailProps {
  status: FluxStatus;
  paused: boolean;
  expanded: boolean;
  dockEdge: DockEdge;
  onToggleExpand: () => void;
  onListen: () => void;
  onTogglePause: () => void;
  onEmergencyStop: () => void;
  onNudgeVertical: (deltaY: number) => void;
}

export function EdgeRail({
  status,
  paused,
  expanded,
  dockEdge,
  onToggleExpand,
  onListen,
  onTogglePause,
  onEmergencyStop,
  onNudgeVertical,
}: EdgeRailProps) {
  const dragStartY = useRef<number | null>(null);

  const handleGripDown = (event: React.PointerEvent<HTMLButtonElement>) => {
    dragStartY.current = event.screenY;
    event.currentTarget.setPointerCapture(event.pointerId);
  };

  const handleGripMove = (event: React.PointerEvent<HTMLButtonElement>) => {
    if (dragStartY.current === null) return;
    const delta = event.screenY - dragStartY.current;
    if (Math.abs(delta) >= 6) {
      dragStartY.current = event.screenY;
      onNudgeVertical(delta);
    }
  };

  const handleGripUp = (event: React.PointerEvent<HTMLButtonElement>) => {
    if (dragStartY.current !== null) {
      dragStartY.current = null;
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    }
  };

  const isActive = status === "listening" || status === "thinking" || status === "working";

  return (
    <aside
      className={`edge-rail edge-rail--${dockEdge} ${expanded ? "edge-rail--expanded" : ""}`}
      aria-label="FLUX Edge Dock"
    >
      <button
        type="button"
        className="rail-grip"
        title="Drag vertically to reposition FLUX along screen edge"
        aria-label="Reposition FLUX vertically"
        onPointerDown={handleGripDown}
        onPointerMove={handleGripMove}
        onPointerUp={handleGripUp}
      >
        <span className="rail-grip-bar" />
      </button>

      <button
        type="button"
        className="rail-core-btn"
        onClick={onToggleExpand}
        title={expanded ? "Collapse FLUX (Esc)" : "Expand FLUX (Ctrl+Space)"}
        aria-label={expanded ? "Collapse FLUX panel" : "Expand FLUX panel"}
        aria-expanded={expanded}
      >
        <FluxCore status={status} size={36} />
      </button>

      <div className="rail-divider" />

      <button
        type="button"
        className={`rail-icon-btn ${status === "listening" ? "is-hot" : ""}`}
        onClick={onListen}
        disabled={paused}
        title="Voice command (Listen 6s)"
        aria-label="Start 6-second voice command"
      >
        <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
          <rect x="7" y="2.5" width="6" height="9.5" rx="3" />
          <path d="M4.5 9.5a5.5 5.5 0 0 0 11 0" />
          <path d="M10 15v2.8M7.2 17.8h5.6" />
        </svg>
      </button>

      <button
        type="button"
        className={`rail-icon-btn ${paused ? "is-paused" : ""}`}
        onClick={onTogglePause}
        title={paused ? "Resume FLUX" : "Pause FLUX"}
        aria-label={paused ? "Resume FLUX" : "Pause FLUX"}
      >
        {paused ? (
          <svg viewBox="0 0 20 20" width="15" height="15" fill="currentColor">
            <path d="M6 4.2L16.2 10 6 15.8V4.2z" />
          </svg>
        ) : (
          <svg viewBox="0 0 20 20" width="15" height="15" fill="currentColor">
            <rect x="5.5" y="4.2" width="3.2" height="11.6" rx="1" />
            <rect x="11.3" y="4.2" width="3.2" height="11.6" rx="1" />
          </svg>
        )}
      </button>

      <button
        type="button"
        className={`rail-icon-btn rail-icon-btn--danger ${isActive ? "is-armed" : ""}`}
        onClick={onEmergencyStop}
        title="Emergency Stop (Ctrl+Shift+X)"
        aria-label="Emergency Stop FLUX"
      >
        <svg viewBox="0 0 20 20" width="14" height="14" fill="currentColor">
          <rect x="4.5" y="4.5" width="11" height="11" rx="2.2" />
        </svg>
      </button>
    </aside>
  );
}
