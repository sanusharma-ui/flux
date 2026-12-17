import { useEffect, useRef, useState } from "react";
import type { ActionPoint, AuraTheme, FluxStatus, GuidanceHighlight } from "../shared/types";

interface ScreenAuraOverlayProps {
  status: FluxStatus;
  auraPreview: boolean;
  liveActive: boolean;
  theme: AuraTheme;
}

const THEME_TITLES: Record<AuraTheme, string> = {
  amber: "AMBER",
  electric: "ELECTRIC BLUE",
  neon: "NEON CYBER",
  aurora: "NORTHERN AURORA",
  prism: "PRISM",
  crimson: "CRIMSON",
};

export function ScreenAuraOverlay({ status, auraPreview, liveActive, theme }: ScreenAuraOverlayProps) {
  const [targets, setTargets] = useState<ActionPoint[]>([]);
  const [guidanceHighlights, setGuidanceHighlights] = useState<GuidanceHighlight[]>([]);
  const highlightTimersRef = useRef<Map<string, number>>(new Map());

  useEffect(() => {
    if (!window.fluxApi?.onActionPoint) return;
    const off = window.fluxApi.onActionPoint((point) => {
      setTargets((prev) => [...prev.slice(-4), point]);
      window.setTimeout(() => {
        setTargets((prev) => prev.filter((item) => item.id !== point.id));
      }, 900);
    });
    return off;
  }, []);

  useEffect(() => {
    const clearAllTimers = () => {
      for (const timerId of highlightTimersRef.current.values()) {
        window.clearTimeout(timerId);
      }
      highlightTimersRef.current.clear();
    };

    const offHighlight = window.fluxApi?.onGuidanceHighlight?.((highlight) => {
      setGuidanceHighlights((prev) => [...prev.slice(-5), highlight]);
      const durationSec = Number.isFinite(highlight.duration) && highlight.duration > 0 ? highlight.duration : 6;
      const durationMs = Math.max(500, Math.min(60000, Math.round(durationSec * 1000)));
      const timerId = window.setTimeout(() => {
        highlightTimersRef.current.delete(highlight.id);
        setGuidanceHighlights((prev) => prev.filter((item) => item.id !== highlight.id));
      }, durationMs);
      highlightTimersRef.current.set(highlight.id, timerId);
    });

    const offClear = window.fluxApi?.onGuidanceClear?.(() => {
      clearAllTimers();
      setGuidanceHighlights([]);
    });

    return () => {
      offHighlight?.();
      offClear?.();
      clearAllTimers();
    };
  }, []);

  const pillText = liveActive
    ? "FLUX LIVE · SCREEN + VOICE ACTIVE · CTRL+SHIFT+X TO STOP"
    : `${
        auraPreview && status === "idle"
          ? `FLUX AURORA · ${THEME_TITLES[theme]}`
          : status === "listening"
            ? "FLUX LISTENING"
            : "FLUX ACTIVE"
      } · CTRL+SHIFT+X TO STOP`;

  return (
    <div className={`aura-overlay aura-overlay--${theme}`} aria-hidden="true">
      <div className="aura-glow" />
      <div className="aura-ribbon" />
      <div className={`aura-pill ${liveActive ? "aura-pill--live" : ""}`}>
        <span className="aura-pill-dot" />
        <span>{pillText}</span>
      </div>

      {guidanceHighlights.map((hl) => {
        const leftPct = Math.max(0, Math.min(100, hl.x / 10));
        const topPct = Math.max(0, Math.min(100, hl.y / 10));
        const widthPct = Math.max(2, Math.min(100, hl.width / 10));
        const heightPct = Math.max(2, Math.min(100, hl.height / 10));
        const labelBelow = hl.y - hl.height / 2 < 90;
        const cleanLabel = hl.label.trim();

        return (
          <div
            key={hl.id}
            className="guidance-box"
            style={{
              left: `${leftPct}%`,
              top: `${topPct}%`,
              width: `${widthPct}%`,
              height: `${heightPct}%`,
            }}
          >
            <div className="guidance-spotlight" />
            <span className="guidance-corner guidance-corner--tl" />
            <span className="guidance-corner guidance-corner--tr" />
            <span className="guidance-corner guidance-corner--bl" />
            <span className="guidance-corner guidance-corner--br" />
            {cleanLabel && (
              <div className={`guidance-label ${labelBelow ? "guidance-label--below" : ""}`}>
                <span className="guidance-label-dot" />
                <span className="guidance-label-text">{cleanLabel}</span>
              </div>
            )}
          </div>
        );
      })}

      {targets.map((pt) => (
        <div
          key={pt.id}
          className="action-target"
          style={{
            left: `${Math.max(0, Math.min(100, pt.x / 10))}%`,
            top: `${Math.max(0, Math.min(100, pt.y / 10))}%`,
          }}
        >
          <span className="action-target-ring" />
          <span className="action-target-dot" />
          <span className="action-target-tag">{pt.tool.replace("_", " ").toUpperCase()}</span>
        </div>
      ))}
    </div>
  );
}
