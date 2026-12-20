import test from "node:test";
import assert from "node:assert/strict";
import { build } from "esbuild";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { summarize, summaryText } from "../public/diagnostics.js";

const failure = { tool: "click", attempt_id: "one", ok: false };
const rows = [
  { seq: 1, category: "OS", stage: "click", level: "error", meta: failure },
  { seq: 2, category: "LIVE", stage: "tool_result", level: "error", meta: failure },
  { seq: 3, category: "LIVE", stage: "tool_result", level: "warn",
    meta: { ...failure, attempt_id: "two", retry_blocked: true } },
  { seq: 4, category: "LIVE", stage: "tool_result", level: "ok",
    meta: { ...failure, attempt_id: "three", retry_of: "one", ok: true } },
].map(e => ({ ...e, ts: Date.now(), detail: "test" }));

test("related errors count once and blocked retries are separate", () => {
  assert.deepEqual(summarize(rows), { issues: 1, errors: 2, warnings: 1, clicks: 2,
    failed: 1, retries: 1, recovered: 1, blocked: 1, dropped: 0 });
  assert.equal(summarize(rows.slice(1)).dropped, 1);
  const independent = { ...rows[1], stage: "verification_error" };
  assert.equal(summarize([...rows, independent]).issues, 2);
  assert.equal(summarize(rows.map(e => ({ ...e, meta: {} }))).issues, 2);
});

test("PDF uses monitor counts and preserves raw event rows", async () => {
  const { outputFiles } = await build({
    entryPoints: [fileURLToPath(new URL("../electron/pdfReport.ts", import.meta.url))],
    platform: "node", bundle: true, write: false, external: ["electron"], format: "cjs",
  });
  const mod = { exports: {} };
  const require = createRequire(import.meta.url);
  const stub = { app: { getVersion: () => "test" } };
  new Function("module", "require", outputFiles[0].text)(mod, name => name === "electron" ? stub : require(name));
  const html = mod.exports.buildDiagnosticReportHtml({
    traces: rows, snapshot: { status: "idle" }, backendConfig: null,
  });
  assert.ok(html.includes(summaryText(summarize(rows))));
  assert.match(html, /Distinct errors<\/span>\s*<span[^>]*>1<\/span>/);
  assert.ok(html.includes("2 errors"));
  assert.ok(html.includes("4 events"));
});
