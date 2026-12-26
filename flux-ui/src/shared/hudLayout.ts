export interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface HudLayout {
  bounds: Box;
  dock: Box;
  panel: Box | null;
  below: boolean;
}

export const BAR_WIDTH = 224;
export const BAR_HEIGHT = 20;
const CONTROLS = 56;
const GAP = 8;
const EDGE = 4;

function clamp(value: number, min: number, max: number) {
  return Math.round(Math.max(min, Math.min(value, max)));
}

// Persist the visible bar's top-left corner. The window grows around it, and
// both the native hit region and the renderer use the same local rectangles.
export function layoutHud(work: Box, anchor: { x: number; y: number } | null, expanded: boolean): HudLayout {
  const right = work.x + work.width - EDGE;
  const bottom = work.y + work.height - EDGE;
  const barWidth = Math.min(BAR_WIDTH, work.width - EDGE * 2);
  const barX = clamp(anchor?.x ?? work.x + (work.width - barWidth) / 2, work.x + EDGE, right - barWidth);
  const barY = clamp(anchor?.y ?? bottom - BAR_HEIGHT, work.y + EDGE, bottom - BAR_HEIGHT);
  const aboveSpace = barY - work.y - EDGE;
  const belowSpace = bottom - barY - BAR_HEIGHT;
  const below = belowSpace > aboveSpace;
  const dockHeight = BAR_HEIGHT + CONTROLS;
  const width = expanded ? Math.min(368, work.width - EDGE * 2) : barWidth;
  const available = Math.max(aboveSpace, belowSpace) - CONTROLS - GAP;
  // Multiples of four keep the bar aligned at common fractional Windows DPI scales.
  const panelHeight = Math.min(512, Math.max(224, Math.floor(available / 4) * 4), work.height - EDGE * 2 - dockHeight - GAP);
  const height = dockHeight + (expanded ? panelHeight + GAP : 0);
  const x = clamp(barX - (width - barWidth) / 2, work.x + EDGE, right - width);
  const y = clamp(below ? barY : barY + BAR_HEIGHT - height, work.y + EDGE, bottom - height);
  return {
    bounds: { x, y, width, height },
    dock: { x: barX - x, y: below ? 0 : height - dockHeight, width: barWidth, height: dockHeight },
    panel: expanded ? { x: 0, y: below ? dockHeight + GAP : 0, width, height: panelHeight } : null,
    below,
  };
}

export function barBounds({ bounds, dock, below }: HudLayout): Box {
  return { x: bounds.x + dock.x, y: bounds.y + dock.y + (below ? 0 : dock.height - BAR_HEIGHT),
    width: dock.width, height: BAR_HEIGHT };
}
