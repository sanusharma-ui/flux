import type { AuraTheme, FluxStatus } from "../shared/types";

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
    </div>
  );
}
