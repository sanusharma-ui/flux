import { summarize, summaryText } from "../public/diagnostics.js";
import { app, BrowserWindow, dialog } from "electron";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import type { BackendConfig, FluxSnapshot, PdfExportResult, TraceCategory, TraceEvent, TraceLevel } from "../src/shared/types";

const SECRET_PATTERNS: Array<{ re: RegExp; replacement: string }> = [
  { re: /AIza[0-9A-Za-z\-_]{16,}/g, replacement: "[REDACTED]" },
  { re: /gsk_[0-9A-Za-z\-_]{16,}/g, replacement: "[REDACTED]" },
  { re: /nvapi-[0-9A-Za-z\-_]{16,}/g, replacement: "[REDACTED]" },
  { re: /sk-[0-9A-Za-z\-_]{20,}/g, replacement: "[REDACTED]" },
  { re: /\b\d{8,12}:[A-Za-z0-9_-]{30,}\b/g, replacement: "[REDACTED]" },
  { re: /Bearer\s+[0-9A-Za-z\-._~+/]+=*/gi, replacement: "Bearer [REDACTED]" },
  { re: /([?&](?:api_)?(?:key|token|code|secret|password|otp)=)[^&\s"'#]+/gi, replacement: "$1[REDACTED]" },
  { re: /\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b/g, replacement: "[REDACTED]" },
  { re: /\b(?:tok|pat|ghp|gho|xox[baprs])_[A-Za-z0-9_-]{4,}\b/g, replacement: "[REDACTED]" },
  {
    re: /\b(password|passwd|pwd|passcode|otp|one[-_\s]?time[-_\s]?(?:code|password)|verification[-_\s]?code|pin|cvv|token|secret)\b(\s*(?:is|[:=])\s*)([^\s,;'"\])}]+)/gi,
    replacement: "$1$2[REDACTED]",
  },
  { re: /\b[\w.+-]+@[\w-]+\.[\w.-]+\b/g, replacement: "[REDACTED_EMAIL]" },
];

const SENSITIVE_META_KEY_RE = /(?:api[_-]?key|secret|token|password|passwd|passcode|otp|pin|cvv|email|authorization|cookie)/i;
const MAX_DETAIL_LEN = 4000;
const MAX_META_LEN = 2000;
const MAX_DATA_URL_LEN = 1_800_000;

export interface PdfReportInput {
  parentWindow: BrowserWindow | null;
  traces: TraceEvent[];
  snapshot: FluxSnapshot;
  backendConfig: BackendConfig | null;
}

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

function pad3(n: number): string {
  return String(n).padStart(3, "0");
}

function formatFileStamp(date: Date): string {
  return (
    `${date.getFullYear()}${pad2(date.getMonth() + 1)}${pad2(date.getDate())}-` +
    `${pad2(date.getHours())}${pad2(date.getMinutes())}${pad2(date.getSeconds())}`
  );
}

function formatLocalDateTime(date: Date): string {
  return (
    `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ` +
    `${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`
  );
}

function formatTraceTime(ts: number): string {
  const d = new Date(Number.isFinite(ts) ? ts : Date.now());
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}.${pad3(d.getMilliseconds())}`;
}

export function redactSecrets(input: string): string {
  let out = input;
  for (const { re, replacement } of SECRET_PATTERNS) {
    out = out.replace(re, replacement);
  }
  return out;
}

function sanitizeMetaValue(value: unknown, depth = 0): unknown {
  if (depth > 5) return "[Truncated]";
  if (typeof value === "string") {
    return redactSecrets(value);
  }
  if (Array.isArray(value)) {
    return value.slice(0, 50).map((item) => sanitizeMetaValue(item, depth + 1));
  }
  if (value && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [key, val] of Object.entries(value as Record<string, unknown>)) {
      if (SENSITIVE_META_KEY_RE.test(key) && typeof val === "string" && val.trim().length > 0) {
        out[key] = "[REDACTED]";
      } else {
        out[key] = sanitizeMetaValue(val, depth + 1);
      }
    }
    return out;
  }
  return value;
}

function serializeMeta(meta?: Record<string, unknown>): string {
  if (!meta || typeof meta !== "object") return "";
  const keys = Object.keys(meta);
  if (keys.length === 0) return "";
  try {
    const clean = sanitizeMetaValue(meta);
    let text = redactSecrets(JSON.stringify(clean));
    if (text.length > MAX_META_LEN) {
      text = `${text.slice(0, MAX_META_LEN)}... [truncated]`;
    }
    return text;
  } catch {
    return "";
  }
}

function truncateText(text: string, maxLen: number): string {
  if (text.length <= maxLen) return text;
  return `${text.slice(0, maxLen)}... [truncated]`;
}

export function escapeHtml(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function normalizeCategory(cat: unknown): TraceCategory {
  const upper = String(cat || "IPC").toUpperCase();
  if (upper === "VOICE" || upper === "AI" || upper === "LIVE" || upper === "OS" || upper === "IPC" || upper === "ERROR") {
    return upper;
  }
  return "IPC";
}

function normalizeLevel(lvl: unknown): TraceLevel {
  const lower = String(lvl || "info").toLowerCase();
  if (lower === "info" || lower === "ok" || lower === "warn" || lower === "error") {
    return lower;
  }
  return "info";
}

function buildProviderSummary(backendConfig: BackendConfig | null, traces: TraceEvent[]): string {
  if (backendConfig) {
    const parts: string[] = [
      `Vision: ${backendConfig.visionProvider}`,
      `Gemini: ${backendConfig.geminiModel || "—"} (${backendConfig.geminiConfigured ? "SET" : "MISSING"})`,
      `Live: ${backendConfig.geminiLiveModel || "—"}`,
      `Groq: ${backendConfig.groqModel || "—"} (${backendConfig.groqConfigured ? "SET" : "MISSING"})`,
      `NVIDIA: ${backendConfig.nvidiaModel || "—"} (${backendConfig.nvidiaConfigured ? "SET" : "MISSING"})`,
      `Whisper STT: ${backendConfig.whisperModel || "—"}${backendConfig.whisperLanguage ? ` (${backendConfig.whisperLanguage})` : ""}`,
    ];
    return parts.join(" · ");
  }

  for (let i = traces.length - 1; i >= 0; i -= 1) {
    const t = traces[i];
    const stage = String(t.stage || "").toLowerCase();
    if (stage === "config_sync" || stage === "config_reload" || stage === "reload" || stage === "startup") {
      const meta = t.meta && typeof t.meta === "object" ? t.meta : null;
      if (meta) {
        const parts: string[] = [];
        const vision = meta.visionProvider ?? meta.vision_provider;
        const gemini = meta.geminiModel ?? meta.gemini_model;
        const live = meta.geminiLiveModel ?? meta.gemini_live_model;
        const groq = meta.groqModel ?? meta.groq_model;
        const nvidia = meta.nvidiaModel ?? meta.nvidia_model;
        const whisper = meta.whisperModel ?? meta.whisper_model;
        if (typeof vision === "string" && vision) parts.push(`Vision: ${vision}`);
        if (typeof gemini === "string" && gemini) parts.push(`Gemini: ${gemini}`);
        if (typeof live === "string" && live) parts.push(`Live: ${live}`);
        if (typeof groq === "string" && groq) parts.push(`Groq: ${groq}`);
        if (typeof nvidia === "string" && nvidia) parts.push(`NVIDIA: ${nvidia}`);
        if (typeof whisper === "string" && whisper) parts.push(`Whisper: ${whisper}`);
        if (parts.length > 0) return parts.join(" · ");
      }
      if (t.detail) return redactSecrets(t.detail);
    }
  }

  return "Provider configuration not synced yet.";
}

export function buildDiagnosticReportHtml(input: Omit<PdfReportInput, "parentWindow">, generatedAt = new Date()): string {
  const { traces, snapshot, backendConfig } = input;

  const stats = summarize(traces);
  const counts = {
    total: traces.length,
    errors: 0,
    warnings: 0,
    VOICE: 0,
    AI: 0,
    LIVE: 0,
    OS: 0,
    IPC: 0,
    ERROR: 0,
  };

  const highlightedIssues: Array<{ index: number; trace: TraceEvent; cat: TraceCategory; lvl: TraceLevel }> = [];

  traces.forEach((trace, idx) => {
    const cat = normalizeCategory(trace.category);
    const lvl = normalizeLevel(trace.level);
    counts[cat] += 1;
    const isErr = cat === "ERROR" || lvl === "error";
    const isWarn = !isErr && lvl === "warn";
    if (isErr) counts.errors += 1;
    if (isWarn) counts.warnings += 1;
    if (isErr || isWarn) {
      highlightedIssues.push({ index: idx + 1, trace, cat, lvl });
    }
  });

  const firstTs = traces.length > 0 ? formatTraceTime(traces[0].ts) : "—";
  const lastTs = traces.length > 0 ? formatTraceTime(traces[traces.length - 1].ts) : "—";
  const timeSpan = traces.length > 0 ? `${firstTs} → ${lastTs}` : "No events captured";

  const osSummary = `${os.type()} ${os.release()} (${process.platform} ${process.arch})`;
  const runtimeSummary = `App v${app.getVersion()} · Electron ${process.versions.electron} · Node ${process.versions.node} · Chromium ${process.versions.chrome}`;
  const providerSummary = buildProviderSummary(backendConfig, traces);

  const liveStatusText = snapshot.liveActive
    ? snapshot.liveMuted
      ? "ACTIVE (MUTED)"
      : "ACTIVE"
    : "OFF";

  const issuesHtml =
    highlightedIssues.length === 0
      ? `<div class="all-clear">
          <strong>All Clear:</strong> No errors or warnings appear in the retained events.
        </div>`
      : `<table class="report-table issues-table">
          <thead>
            <tr>
              <th class="col-idx">#</th>
              <th class="col-time">Time</th>
              <th class="col-cat">Cat</th>
              <th class="col-lvl">Level</th>
              <th class="col-stage">Stage</th>
              <th>Detail &amp; Metadata</th>
            </tr>
          </thead>
          <tbody>
            ${highlightedIssues
              .map(({ index, trace, cat, lvl }) => {
                const isErr = cat === "ERROR" || lvl === "error";
                const rowCls = isErr ? "row-error" : "row-warn";
                const detail = escapeHtml(truncateText(redactSecrets(String(trace.detail || "")), MAX_DETAIL_LEN));
                const stage = escapeHtml(redactSecrets(String(trace.stage || "event")));
                const metaStr = serializeMeta(trace.meta);
                const metaHtml = metaStr ? `<div class="meta-box">${escapeHtml(metaStr)}</div>` : "";
                return `<tr class="${rowCls}">
                  <td class="mono muted idx-cell">${index}</td>
                  <td class="mono nowrap time-cell">${escapeHtml(formatTraceTime(trace.ts))}</td>
                  <td class="cat-cell"><span class="pill cat-${cat}">${cat}</span></td>
                  <td class="lvl-cell"><span class="pill lvl-${isErr ? "error" : "warn"}">${isErr ? "ERROR" : "WARN"}</span></td>
                  <td class="mono stage-cell">${stage}</td>
                  <td class="detail-cell"><div class="detail-text">${detail}</div>${metaHtml}</td>
                </tr>`;
              })
              .join("")}
          </tbody>
        </table>`;

  const timelineRowsHtml =
    traces.length === 0
      ? `<tr><td colspan="6" class="empty-cell">No telemetry events were captured in the activity monitor buffer.</td></tr>`
      : traces
          .map((trace, idx) => {
            const cat = normalizeCategory(trace.category);
            const lvl = normalizeLevel(trace.level);
            const rowCls =
              cat === "ERROR" || lvl === "error"
                ? "row-error"
                : lvl === "warn"
                  ? "row-warn"
                  : lvl === "ok"
                    ? "row-ok"
                    : "";
            const detail = escapeHtml(truncateText(redactSecrets(String(trace.detail || "")), MAX_DETAIL_LEN));
            const stage = escapeHtml(redactSecrets(String(trace.stage || "event")));
            const metaStr = serializeMeta(trace.meta);
            const metaHtml = metaStr ? `<div class="meta-box">${escapeHtml(metaStr)}</div>` : "";
            return `<tr class="${rowCls}">
              <td class="mono muted idx-cell">${idx + 1}</td>
              <td class="mono nowrap time-cell">${escapeHtml(formatTraceTime(trace.ts))}</td>
              <td class="cat-cell"><span class="pill cat-${cat}">${cat}</span></td>
              <td class="lvl-cell"><span class="pill lvl-${lvl}">${lvl.toUpperCase()}</span></td>
              <td class="mono stage-cell">${stage}</td>
              <td class="detail-cell"><div class="detail-text">${detail}</div>${metaHtml}</td>
            </tr>`;
          })
          .join("");

  return `<!doctype html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>FLUX Diagnostic &amp; Activity Report</title>
  <style>
    * {
      box-sizing: border-box;
    }

    html, body {
      margin: 0;
      padding: 0;
      background: #ffffff;
      color: #111827;
      font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, "Inter", Arial, sans-serif;
      font-size: 9.5pt;
      line-height: 1.4;
      -webkit-print-color-adjust: exact;
      print-color-adjust: exact;
    }

    .mono {
      font-family: "Cascadia Mono", "Consolas", "JetBrains Mono", ui-monospace, Menlo, monospace;
    }

    .nowrap {
      white-space: nowrap;
    }

    .muted {
      color: #6b7280;
    }

    .report-header {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 16px;
      padding-bottom: 12px;
      margin-bottom: 14px;
      border-bottom: 2px solid #f59e0b;
    }

    .brand-row {
      display: flex;
      align-items: center;
      gap: 8px;
      margin-bottom: 4px;
    }

    .brand-tag {
      display: inline-block;
      background: #111827;
      color: #fbbf24;
      font-weight: 700;
      font-size: 9pt;
      letter-spacing: 0.12em;
      padding: 2px 7px;
      border-radius: 4px;
    }

    .report-title {
      margin: 0;
      font-size: 16pt;
      font-weight: 700;
      color: #0f172a;
      letter-spacing: -0.01em;
    }

    .report-subtitle {
      margin: 3px 0 0;
      font-size: 8.5pt;
      color: #4b5563;
    }

    .header-meta {
      text-align: right;
      font-size: 8pt;
      color: #4b5563;
      line-height: 1.5;
      white-space: nowrap;
    }

    .header-meta strong {
      color: #111827;
    }

    .info-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 10px;
      margin-bottom: 12px;
    }

    .info-card {
      background: #f8fafc;
      border: 1px solid #e2e8f0;
      border-radius: 6px;
      padding: 8px 10px;
      break-inside: avoid;
    }

    .info-card--full {
      grid-column: 1 / -1;
    }

    .info-card-title {
      font-size: 7.5pt;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: #64748b;
      margin: 0 0 6px;
    }

    .kv-list {
      display: grid;
      grid-template-columns: auto 1fr;
      gap: 3px 10px;
      font-size: 8.5pt;
    }

    .kv-key {
      color: #64748b;
      font-weight: 600;
      white-space: nowrap;
    }

    .kv-val {
      color: #0f172a;
      word-break: break-word;
    }

    .state-badges {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }

    .state-chip {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      font-size: 8pt;
      font-weight: 600;
      padding: 2px 7px;
      border-radius: 4px;
      border: 1px solid #cbd5e1;
      background: #ffffff;
      color: #334155;
    }

    .state-chip--ok {
      background: #ecfdf5;
      border-color: #a7f3d0;
      color: #065f46;
    }

    .state-chip--warn {
      background: #fffbeb;
      border-color: #fde68a;
      color: #92400e;
    }

    .state-chip--err {
      background: #fef2f2;
      border-color: #fecaca;
      color: #991b1b;
    }

    .provider-text {
      font-size: 8.2pt;
      color: #1e293b;
      word-break: break-word;
    }

    .metrics-grid {
      display: grid;
      grid-template-columns: repeat(7, 1fr);
      gap: 6px;
      margin-bottom: 16px;
      break-inside: avoid;
    }

    .metric-box {
      border: 1px solid #e2e8f0;
      border-radius: 6px;
      padding: 6px 7px;
      text-align: center;
      background: #ffffff;
    }

    .metric-box--error {
      background: #fef2f2;
      border-color: #fca5a5;
    }

    .metric-label {
      display: block;
      font-size: 7pt;
      font-weight: 700;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      color: #64748b;
      margin-bottom: 2px;
    }

    .metric-val {
      display: block;
      font-size: 13pt;
      font-weight: 700;
      color: #0f172a;
      line-height: 1.15;
    }

    .metric-box--error .metric-val {
      color: #dc2626;
    }

    .metric-sub {
      display: block;
      font-size: 6.8pt;
      color: #64748b;
      margin-top: 1px;
    }

    .section-heading {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin: 14px 0 7px;
      padding-bottom: 4px;
      border-bottom: 1px solid #cbd5e1;
      break-after: avoid;
    }

    .section-heading h2 {
      margin: 0;
      font-size: 11pt;
      font-weight: 700;
      color: #0f172a;
    }

    .section-count {
      font-size: 8pt;
      font-weight: 600;
      color: #64748b;
    }

    .all-clear {
      background: #ecfdf5;
      border: 1px solid #a7f3d0;
      border-left: 3px solid #10b981;
      color: #065f46;
      padding: 8px 10px;
      border-radius: 5px;
      font-size: 8.8pt;
      margin-bottom: 12px;
      break-inside: avoid;
    }

    .report-table {
      width: 100%;
      border-collapse: collapse;
      table-layout: fixed;
      font-size: 8pt;
      margin-bottom: 14px;
    }

    .report-table thead {
      display: table-header-group;
    }

    .report-table th {
      background: #f1f5f9;
      color: #334155;
      font-weight: 700;
      text-align: left;
      padding: 5px 6px;
      border-top: 1px solid #cbd5e1;
      border-bottom: 1px solid #cbd5e1;
      font-size: 7.4pt;
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }

    .report-table td {
      padding: 5px 6px;
      border-bottom: 1px solid #e2e8f0;
      vertical-align: top;
      word-break: break-word;
      overflow-wrap: anywhere;
    }

    .report-table tr {
      break-inside: avoid;
      page-break-inside: avoid;
    }

    .report-table tbody tr:nth-child(even) {
      background: #fafafa;
    }

    .col-idx { width: 30px; }
    .col-time { width: 92px; }
    .col-cat { width: 64px; }
    .col-lvl { width: 52px; }
    .col-stage { width: 108px; }

    .report-table th.col-time,
    .report-table td.time-cell {
      white-space: nowrap;
      padding-right: 10px;
    }

    .report-table td.time-cell {
      font-size: 7.5pt;
      font-variant-numeric: tabular-nums;
      word-break: normal;
      overflow-wrap: normal;
    }

    .report-table td.idx-cell {
      font-size: 7.5pt;
      white-space: nowrap;
      word-break: normal;
      overflow-wrap: normal;
    }

    .report-table td.cat-cell,
    .report-table td.lvl-cell {
      white-space: nowrap;
    }

    .row-error td {
      background: #fef2f2 !important;
    }

    .row-error td:first-child {
      box-shadow: inset 3px 0 0 #dc2626;
    }

    .row-warn td {
      background: #fffbeb !important;
    }

    .row-warn td:first-child {
      box-shadow: inset 3px 0 0 #d97706;
    }

    .row-ok td:first-child {
      box-shadow: inset 3px 0 0 #059669;
    }

    .pill {
      display: inline-block;
      font-family: "Cascadia Mono", "Consolas", ui-monospace, monospace;
      font-size: 6.9pt;
      font-weight: 700;
      padding: 1px 4px;
      border-radius: 3px;
      text-align: center;
      white-space: nowrap;
    }

    .cat-VOICE { background: #dcfce7; color: #166534; }
    .cat-AI    { background: #e0f2fe; color: #075985; }
    .cat-LIVE  { background: #fef3c7; color: #92400e; }
    .cat-OS    { background: #ede9fe; color: #5b21b6; }
    .cat-IPC   { background: #cffafe; color: #155e75; }
    .cat-ERROR { background: #fee2e2; color: #991b1b; }

    .lvl-info  { background: #f1f5f9; color: #475569; }
    .lvl-ok    { background: #d1fae5; color: #065f46; }
    .lvl-warn  { background: #fef3c7; color: #92400e; }
    .lvl-error { background: #fee2e2; color: #991b1b; }

    .stage-cell {
      font-size: 7.4pt;
      color: #334155;
    }

    .detail-text {
      color: #0f172a;
      white-space: pre-wrap;
    }

    .meta-box {
      margin-top: 3px;
      padding: 3px 5px;
      background: rgba(15, 23, 42, 0.04);
      border: 1px solid #e2e8f0;
      border-radius: 3px;
      font-family: "Cascadia Mono", "Consolas", ui-monospace, monospace;
      font-size: 7pt;
      color: #475569;
      white-space: pre-wrap;
      word-break: break-word;
      overflow-wrap: anywhere;
    }

    .empty-cell {
      text-align: center;
      color: #64748b;
      padding: 18px 8px !important;
      font-style: italic;
    }

    .report-footer {
      margin-top: 16px;
      padding-top: 8px;
      border-top: 1px solid #e2e8f0;
      display: flex;
      justify-content: space-between;
      font-size: 7.5pt;
      color: #64748b;
      break-inside: avoid;
    }
  </style>
</head>
<body>
  <header class="report-header">
    <div>
      <div class="brand-row">
        <span class="brand-tag mono">FLUX</span>
        <span class="muted mono" style="font-size:8pt;">DIAGNOSTIC EXPORT</span>
      </div>
      <h1 class="report-title">FLUX Diagnostic &amp; Activity Report</h1>
      <p class="report-subtitle">End-to-end voice telemetry, AI model routing, Live Mode stream stats, OS actions, and IPC trace log.</p>
    </div>
    <div class="header-meta mono">
      <div><strong>Generated:</strong> ${escapeHtml(formatLocalDateTime(generatedAt))}</div>
      <div><strong>UTC:</strong> ${escapeHtml(generatedAt.toISOString())}</div>
      <div><strong>Event Span:</strong> ${escapeHtml(timeSpan)}</div>
    </div>
  </header>

  <section class="info-grid">
    <div class="info-card">
      <h3 class="info-card-title">System &amp; Runtime Environment</h3>
      <div class="kv-list">
        <span class="kv-key">OS</span>
        <span class="kv-val mono">${escapeHtml(osSummary)}</span>
        <span class="kv-key">Runtime</span>
        <span class="kv-val mono">${escapeHtml(runtimeSummary)}</span>
      </div>
    </div>

    <div class="info-card">
      <h3 class="info-card-title">Current FLUX State</h3>
      <div class="state-badges mono">
        <span class="state-chip ${snapshot.connected ? "state-chip--ok" : "state-chip--err"}">Backend: ${snapshot.connected ? "CONNECTED" : "OFFLINE"}</span>
        <span class="state-chip ${snapshot.status === "error" || snapshot.status === "offline" ? "state-chip--err" : snapshot.status === "idle" ? "state-chip--ok" : "state-chip--warn"}">Status: ${escapeHtml(snapshot.status.toUpperCase())}</span>
        <span class="state-chip ${snapshot.liveActive ? "state-chip--ok" : ""}">Live: ${escapeHtml(liveStatusText)}</span>
        <span class="state-chip ${snapshot.paused ? "state-chip--warn" : ""}">Paused: ${snapshot.paused ? "YES" : "NO"}</span>
        <span class="state-chip ${snapshot.telegramConnected ? "state-chip--ok" : ""}">Telegram: ${snapshot.telegramConnected ? "ON" : "OFF"}</span>
      </div>
    </div>

    <div class="info-card info-card--full">
      <h3 class="info-card-title">Active Provider Summary</h3>
      <div class="provider-text mono">${escapeHtml(providerSummary)}</div>
    </div>
  </section>

  <section class="metrics-grid">
    <div class="metric-box">
      <span class="metric-label">Total Events</span>
      <span class="metric-val mono">${counts.total}</span>
    </div>
    <div class="metric-box ${counts.errors > 0 ? "metric-box--error" : ""}">
      <span class="metric-label">Distinct errors</span>
      <span class="metric-val mono">${stats.issues}</span>
      <span class="metric-sub mono">${stats.warnings} warn</span>
    </div>
    <div class="metric-box">
      <span class="metric-label">Voice</span>
      <span class="metric-val mono">${counts.VOICE}</span>
    </div>
    <div class="metric-box">
      <span class="metric-label">AI</span>
      <span class="metric-val mono">${counts.AI}</span>
    </div>
    <div class="metric-box">
      <span class="metric-label">Live</span>
      <span class="metric-val mono">${counts.LIVE}</span>
    </div>
    <div class="metric-box">
      <span class="metric-label">OS events</span>
      <span class="metric-val mono">${counts.OS}</span>
    </div>
    <div class="metric-box">
      <span class="metric-label">IPC</span>
      <span class="metric-val mono">${counts.IPC}</span>
    </div>
  </section>

  <section>
    <div class="section-heading">
      <h2>Error and warning events</h2>
      <span class="section-count mono">${counts.errors} error${counts.errors === 1 ? "" : "s"} · ${counts.warnings} warning${counts.warnings === 1 ? "" : "s"}</span>
    </div>
    <p class="provider-text mono">${escapeHtml(summaryText(stats))}</p>
    <p>Distinct errors group OS failures with their Live tool results. Individual events appear below.
    Retries link the same action and target within 30 seconds. Delivery counts completed actions. A verified effect confirms a step only. Check the final goal separately.</p>
    ${issuesHtml}
  </section>

  <section>
    <div class="section-heading">
      <h2>Retained event timeline</h2>
      <span class="section-count mono">${counts.total} event${counts.total === 1 ? "" : "s"}</span>
    </div>
    <table class="report-table">
      <thead>
        <tr>
          <th class="col-idx">#</th>
          <th class="col-time">Time</th>
          <th class="col-cat">Cat</th>
          <th class="col-lvl">Level</th>
          <th class="col-stage">Stage</th>
          <th>Detail &amp; Metadata</th>
        </tr>
      </thead>
      <tbody>
        ${timelineRowsHtml}
      </tbody>
    </table>
  </section>

  <footer class="report-footer mono">
    <span>FLUX Activity Monitor · API keys &amp; secrets automatically redacted</span>
    <span>Generated ${escapeHtml(formatLocalDateTime(generatedAt))}</span>
  </footer>
</body>
</html>`;
}

function resolveDefaultDesktopPath(filename: string): string {
  try {
    return path.join(app.getPath("desktop"), filename);
  } catch {
    return path.join(os.homedir(), filename);
  }
}

export async function exportDiagnosticPdfReport(input: PdfReportInput): Promise<PdfExportResult> {
  const generatedAt = new Date();
  const defaultFilename = `FLUX-Diagnostic-Report-${formatFileStamp(generatedAt)}.pdf`;
  const defaultPath = resolveDefaultDesktopPath(defaultFilename);

  const dialogOptions: Electron.SaveDialogOptions = {
    title: "Save FLUX Diagnostic PDF Report",
    defaultPath,
    filters: [{ name: "PDF Report", extensions: ["pdf"] }],
    properties: ["showOverwriteConfirmation"],
  };

  let saveResult: Electron.SaveDialogReturnValue;
  try {
    saveResult =
      input.parentWindow && !input.parentWindow.isDestroyed()
        ? await dialog.showSaveDialog(input.parentWindow, dialogOptions)
        : await dialog.showSaveDialog(dialogOptions);
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : String(err) };
  }

  if (saveResult.canceled || !saveResult.filePath) {
    return { ok: false, cancelled: true };
  }

  const filePath = saveResult.filePath;
  const html = buildDiagnosticReportHtml(
    {
      traces: input.traces,
      snapshot: input.snapshot,
      backendConfig: input.backendConfig,
    },
    generatedAt,
  );

  let win: BrowserWindow | null = null;
  let tempHtmlPath: string | null = null;

  try {
    win = new BrowserWindow({
      show: false,
      width: 900,
      height: 1200,
      webPreferences: {
        javascript: false,
        nodeIntegration: false,
        contextIsolation: true,
      },
    });

    const dataUrl = `data:text/html;charset=utf-8,${encodeURIComponent(html)}`;
    if (dataUrl.length <= MAX_DATA_URL_LEN) {
      await win.loadURL(dataUrl);
    } else {
      tempHtmlPath = path.join(os.tmpdir(), `flux-report-${Date.now()}-${process.pid}.html`);
      await fs.writeFile(tempHtmlPath, html, "utf-8");
      await win.loadFile(tempHtmlPath);
    }

    const pdfBuffer = await win.webContents.printToPDF({
      printBackground: true,
      pageSize: "A4",
      margins: {
        top: 0.4,
        bottom: 0.4,
        left: 0.4,
        right: 0.4,
      },
    });

    await fs.writeFile(filePath, pdfBuffer);
    return { ok: true, path: filePath };
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : String(err) };
  } finally {
    if (win && !win.isDestroyed()) {
      win.destroy();
    }
    if (tempHtmlPath) {
      await fs.unlink(tempHtmlPath).catch(() => {});
    }
  }
}
