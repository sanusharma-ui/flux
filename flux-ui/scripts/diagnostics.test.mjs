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

test("effect rows across both modes are counted once per attempt", () => {
  const effect = { category: "OS", stage: "action_outcome",
    meta: { attempt_id: "three", delivery: "delivered", effect: "unknown" } };
  const verified = { ...effect, meta: { ...effect.meta, attempt_id: "four", effect: "verified" } };
  const stats = summarize([...rows, effect, effect, verified]);
  assert.equal(stats.delivered, 2);
  assert.equal(stats.verified, 1);
  assert.equal(stats.clicks, 2);
  assert.match(summaryText(stats), /Delivered 2.*Verified effects 1/);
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
  const traces = [...rows, { ...rows[3], seq: 5, category: "OS", stage: "action_outcome",
    meta: { attempt_id: "three", delivery: "delivered", effect: "unknown" } }];
  const html = mod.exports.buildDiagnosticReportHtml({
    traces, snapshot: { status: "idle" }, backendConfig: null,
  });
  assert.ok(html.includes(summaryText(summarize(traces))));
  assert.match(html, /Delivered 1.*Verified effects 0.*Unknown effects 1/);
  assert.match(html, /Distinct errors<\/span>\s*<span[^>]*>1<\/span>/);
  assert.ok(html.includes("2 errors"));
  assert.ok(html.includes("5 events"));

  const emailMarker = "phase6_pdf_user@example.test";
  const tokenMarker = "tok_" + "PdfAuditSecret7711";
  const passMarker = "PdfPass_9981!";
  const otpMarker = "614928";
  const scrubbedHtml = mod.exports.buildDiagnosticReportHtml({
    traces: [{
      seq: 1, category: "OS", stage: "audit", level: "info", ts: Date.now(),
      detail: `email=${emailMarker} token=${tokenMarker} password=${passMarker} otp=${otpMarker}`,
      meta: { email: emailMarker, otp: otpMarker, url: `https://example.test/?token=${tokenMarker}` },
    }],
    snapshot: { status: "idle" },
    backendConfig: null,
  });
  for (const marker of [emailMarker, tokenMarker, passMarker, otpMarker]) {
    assert.ok(!scrubbedHtml.includes(marker), `Leaked marker into PDF: ${marker}`);
  }
});
