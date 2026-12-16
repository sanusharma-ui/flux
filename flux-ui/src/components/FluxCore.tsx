import type { FluxStatus } from "../shared/types";

interface FluxCoreProps {
  status: FluxStatus;
  size?: number;
}

export function FluxCore({ status, size = 34 }: FluxCoreProps) {
  return (
    <span className={`flux-core flux-core--${status}`} style={{ width: size, height: size }} aria-hidden="true">
      <svg viewBox="0 0 44 44" width={size} height={size} className="flux-core-svg">
        <defs>
          <linearGradient id="fluxEmberGrad" x1="0%" y1="0%" x2="100%" y2="100%">
            <stop offset="0%" stopColor="#fbbf24" />
            <stop offset="55%" stopColor="#f59e0b" />
            <stop offset="100%" stopColor="#ff5a26" />
          </linearGradient>
        </defs>

        <circle cx="22" cy="22" r="19" className="flux-core-track" />
        <circle
          cx="22"
          cy="22"
          r="19"
          className="flux-core-arc"
          strokeDasharray="34 86"
          strokeLinecap="round"
        />
        <polygon
          points="22,9 32,22 22,35 12,22"
          className="flux-core-diamond"
        />
        <circle cx="22" cy="22" r="4.2" className="flux-core-nucleus" />
      </svg>
    </span>
  );
}
