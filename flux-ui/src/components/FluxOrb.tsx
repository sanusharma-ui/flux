import type React from "react";
import { useId, useRef } from "react";
import type { FluxStatus } from "../shared/types";

interface FluxOrbProps {
  status: FluxStatus;
  liveActive?: boolean;
  onExpand: () => void;
  onMoveBy: (dx: number, dy: number) => void;
}

const TOOLTIP_BY_STATUS: Record<FluxStatus, string> = {
  connecting: "FLUX — Connecting (click to open, drag to move)",
  idle: "FLUX — Ready (click to open, drag to move)",
  listening: "FLUX — Listening (click to open)",
  thinking: "FLUX — Thinking (click to open)",
  working: "FLUX — Working (click to open)",
  paused: "FLUX — Paused (click to open)",
  error: "FLUX — Attention needed (click to open)",
  offline: "FLUX — Offline (click to open)",
};

export function FluxOrb({ status, liveActive = false, onExpand, onMoveBy }: FluxOrbProps) {
  const gradId = useId();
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

  const label = liveActive ? "FLUX — Live Mode Active (click to open)" : TOOLTIP_BY_STATUS[status];

  return (
    <button
      type="button"
      className={`orb-panel orb-panel--${orbState} ${liveActive ? "orb-panel--live" : ""}`}
      title={label}
      aria-label={label}
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={handlePointerUp}
      onKeyDown={handleKeyDown}
    >
      <span className="orb-aura-halo" aria-hidden="true" />
      <span className="orb-pulse-wave" aria-hidden="true" />
      <svg className="orb-svg" viewBox="0 0 44 44" width="42" height="42" aria-hidden="true">
        <defs>
          <radialGradient id={gradId} cx="50%" cy="45%" r="55%">
            <stop offset="0%" stopColor="var(--orb-accent)" stopOpacity="0.45" />
            <stop offset="65%" stopColor="var(--orb-accent)" stopOpacity="0.12" />
            <stop offset="100%" stopColor="var(--orb-accent)" stopOpacity="0" />
          </radialGradient>
        </defs>

        {/* Ambient core glow */}
        <circle cx="22" cy="22" r="15" fill={`url(#${gradId})`} className="orb-core-glow" />

        {/* Subtle outer orbital track */}
        <circle cx="22" cy="22" r="18" className="orb-track" />

        {/* Primary rotating energy arc */}
        <circle
          cx="22"
          cy="22"
          r="18"
          className="orb-ring"
          strokeDasharray="30 84"
          strokeLinecap="round"
        />

        {/* Secondary counter-rotating micro arc */}
        <circle
          cx="22"
          cy="22"
          r="13.5"
          className="orb-ring-inner"
          strokeDasharray="16 69"
          strokeLinecap="round"
        />

        {/* Central FLUX diamond glyph */}
        <path
          className="orb-glyph"
          d="M22 12.2L28.8 22L22 31.8L15.2 22Z"
        />

        {/* Inner specular facet */}
        <path
          className="orb-glyph-facet"
          d="M22 15.6L26 22L22 28.4L18 22Z"
        />

        {/* Living core nucleus */}
        <circle cx="22" cy="22" r="2.6" className="orb-center" />
      </svg>
      {liveActive && <span className="orb-live-pip" aria-hidden="true" />}
    </button>
  );
}
