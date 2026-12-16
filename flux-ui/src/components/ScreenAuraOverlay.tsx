import type { FluxStatus } from "../shared/types";

interface ScreenAuraOverlayProps {
  status: FluxStatus;
  auraPreview: boolean;
}

export function ScreenAuraOverlay({ status, auraPreview }: ScreenAuraOverlayProps) {
  const label = auraPreview && status === "idle"
    ? "FLUX SCREEN AURA PREVIEW • PHASE 2 VISION READY"
    : status === "listening"
      ? "FLUX LISTENING • CTRL+SHIFT+X TO STOP"
      : "FLUX ACTIVE • CTRL+SHIFT+X TO STOP";

  return (
    <div className="aura-overlay" aria-hidden="true">
      <div className="aura-frame" />
      <div className="aura-pill">
        <span className="aura-pill-dot" />
        <span>{label}</span>
      </div>
    </div>
  );
}
