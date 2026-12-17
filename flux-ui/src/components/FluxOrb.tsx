import type React from "react";
import { useRef } from "react";
import type { FluxStatus } from "../shared/types";

interface FluxOrbProps {
  status: FluxStatus;
  liveActive?: boolean;
  onExpand: () => void;
  onMoveBy: (dx: number, dy: number) => void;
}

const TOOLTIP_BY_STATUS: Record<FluxStatus, string> = {
  connecting: "FLUX — Connecting (click to open, drag to move)",
  idle: "FLUX — Idle (click to open, drag to move)",
  listening: "FLUX — Listening (click to open)",
  thinking: "FLUX — Working (click to open)",
  working: "FLUX — Working (click to open)",
  paused: "FLUX — Paused (click to open)",
  error: "FLUX — Attention needed (click to open)",
  offline: "FLUX — Offline (click to open)",
};

export function FluxOrb({ status, liveActive = false, onExpand, onMoveBy }: FluxOrbProps) {
  const dragState = useRef<{
    active: boolean;
    moved: boolean;
    startX: number;
    startY: number;
    lastX: number;
    lastY: number;
  }>({
    active: false,
    moved: false,
    startX: 0,
    startY: 0,
    lastX: 0,
    lastY: 0,
  });

  const handlePointerDown = (event: React.PointerEvent<HTMLButtonElement>) => {
    if (event.button !== 0) return;
    dragState.current = {
      active: true,
      moved: false,
      startX: event.screenX,
      startY: event.screenY,
      lastX: event.screenX,
      lastY: event.screenY,
    };
    event.currentTarget.setPointerCapture(event.pointerId);
  };

  const handlePointerMove = (event: React.PointerEvent<HTMLButtonElement>) => {
    const state = dragState.current;
    if (!state.active) return;

    const totalDx = event.screenX - state.startX;
    const totalDy = event.screenY - state.startY;
    if (!state.moved && Math.hypot(totalDx, totalDy) > 4) {
      state.moved = true;
    }

    if (state.moved) {
      const dx = event.screenX - state.lastX;
      const dy = event.screenY - state.lastY;
      if (dx !== 0 || dy !== 0) {
        state.lastX = event.screenX;
        state.lastY = event.screenY;
        onMoveBy(dx, dy);
      }
    }
  };

  const handlePointerUp = (event: React.PointerEvent<HTMLButtonElement>) => {
    const state = dragState.current;
    if (!state.active) return;
    state.active = false;
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
    if (!state.moved) {
      onExpand();
    }
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onExpand();
    }
  };

  const orbState =
    status === "thinking" || status === "working" || status === "connecting"
      ? "working"
      : liveActive || status === "listening"
        ? "listening"
        : status === "paused" || status === "offline"
          ? "paused"
          : status === "error"
            ? "error"
            : "idle";

  return (
    <button
      type="button"
      className={`orb-panel orb-panel--${orbState}`}
      aria-label={liveActive ? "FLUX — Live Mode Active (click to open)" : TOOLTIP_BY_STATUS[status]}
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={handlePointerUp}
      onKeyDown={handleKeyDown}
    >
      <svg className="orb-svg" viewBox="0 0 40 40" width="38" height="38" aria-hidden="true">
        <circle cx="20" cy="20" r="16.5" className="orb-track" />
        <circle
          cx="20"
          cy="20"
          r="16.5"
          className="orb-ring"
          strokeDasharray="28 76"
          strokeLinecap="round"
        />
        <path
          className="orb-glyph"
          d="M20 11.5L26.2 20L20 28.5L13.8 20Z"
        />
        <circle cx="20" cy="20" r="2.6" className="orb-center" />
      </svg>
    </button>
  );
}
