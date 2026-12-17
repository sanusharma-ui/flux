import { useEffect, useState } from "react";
import type { ActionPoint, AuraTheme, FluxStatus } from "../shared/types";

interface ScreenAuraOverlayProps {
  status: FluxStatus;
  auraPreview: boolean;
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

export function ScreenAuraOverlay({ status, auraPreview, theme }: ScreenAuraOverlayProps) {
  const [targets, setTargets] = useState<ActionPoint[]>([]);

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

  const modeLabel =
    auraPreview && status === "idle"
      ? `FLUX AURORA · ${THEME_TITLES[theme]}`
      : status === "listening"
        ? "FLUX LISTENING"
        : "FLUX ACTIVE";

  return (
    <div className={`aura-overlay aura-overlay--${theme}`} aria-hidden="true">
      <div className="aura-glow" />
      <div className="aura-ribbon" />
      <div className="aura-pill">
        <span className="aura-pill-dot" />
        <span>{modeLabel} · CTRL+SHIFT+X TO STOP</span>
      </div>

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
