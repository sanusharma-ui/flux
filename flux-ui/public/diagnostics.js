// Shared by the monitor renderer and Electron PDF exporter.
export const HISTORY_LIMIT = 2000;
const clicks = new Set(["click", "double_click", "right_click", "click_id", "click_element", "type_into_id"]);

export function isError(e) {
  return e.category === "ERROR" || e.level === "error";
}

export function summarize(events) {
  const failures = new Set(), warnings = new Set(), results = new Set();
  const outcomes = new Set();
  const stats = { issues: 0, errors: 0, warnings: 0, clicks: 0, failed: 0, retries: 0, recovered: 0,
    blocked: 0, dropped: Math.max(0, (events[0]?.seq || 1) - 1) };
  for (const e of events) {
    const meta = e.meta || {};
    const id = meta.attempt_id;
    if (id && e.category === "OS" && e.stage === "action_outcome" && !outcomes.has(id)) {
      outcomes.add(id);
      stats.delivered ??= 0;
      stats.verified ??= 0;
      if (meta.delivery === "delivered") {
        stats.delivered++;
        if (meta.effect === "verified") stats.verified++;
      }
    }
    // Group only the OS action and its Live result. Keep transport and capture errors independent.
    const action = e.category === "LIVE" && e.stage === "tool_result";
    const key = id && (action || (e.category === "OS" && e.stage === meta.tool)) ? id : e;
    if (isError(e)) {
      stats.errors++;
      failures.add(key);
    } else if (e.level === "warn") warnings.add(key);
    if (!action || !clicks.has(meta.tool) || typeof meta.ok !== "boolean") continue;
    if (id && results.has(id)) continue;
    if (id) results.add(id);
    if (meta.retry_blocked) {
      stats.blocked++;
      continue;
    }
    stats.clicks++;
    if (!meta.ok) stats.failed++;
    if (meta.retry_of) {
      stats.retries++;
      if (meta.ok) stats.recovered++;
    }
  }
  for (const key of failures) warnings.delete(key);
  stats.issues = failures.size;
  stats.warnings = warnings.size;
  return stats;
}

export function summaryText(stats) {
  const parts = [
    "Live clicks " + stats.clicks, "Failed " + stats.failed, "Retries " + stats.retries,
    "Retry succeeded " + stats.recovered, "Blocked " + stats.blocked,
  ];
  if (stats.delivered !== undefined) {
    parts.push("All modes: Delivered " + stats.delivered, "Verified effects " + stats.verified,
      "Unknown effects " + (stats.delivered - stats.verified));
  }
  if (stats.dropped) parts.push(stats.dropped + (stats.dropped === 1 ? " older event omitted" : " older events omitted"));
  return parts.join("  /  ");
}
