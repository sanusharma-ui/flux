import test from "node:test";
import assert from "node:assert/strict";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";

const { outputFiles } = await build({
  entryPoints: [fileURLToPath(new URL("../src/shared/hudLayout.ts", import.meta.url))],
  platform: "node", bundle: true, write: false, format: "esm",
});
const { layoutHud, barBounds } = await import("data:text/javascript," + encodeURIComponent(outputFiles[0].text));

const desktop = { x: 0, y: 0, width: 1536, height: 816 };

test("initial HUD is bottom-centred and opening chat preserves alignment at 125% scaling", () => {
  const closed = layoutHud(desktop, null, false);
  const open = layoutHud(desktop, null, true);
  assert.equal(closed.panel, null);
  assert.equal(closed.below, false);
  assert.equal(closed.bounds.x + closed.bounds.width / 2, desktop.width / 2);
  assert.equal(open.bounds.height % 4, 0);
  assert.deepEqual(barBounds(closed), barBounds(open));
  assert.ok(open.panel.y + open.panel.height < open.dock.y);
});

test("controls and panel flip below a top-edge bar and remain on its display", () => {
  const work = { x: -1280, y: -96, width: 1280, height: 720 };
  const open = layoutHud(work, { x: -5, y: -96 }, true);
  assert.equal(open.below, true);
  assert.equal(open.dock.y, 0);
  assert.ok(open.dock.height < open.panel.y);
  assert.ok(open.bounds.x + open.bounds.width <= 0);
  assert.equal(open.dock.x + open.dock.width, open.panel.width);
});

test("dragging across the work area keeps both states accessible without moving the bar", () => {
  for (const work of [desktop, { x: -1366, y: 25, width: 1366, height: 620 }]) {
    for (const x of [work.x - 300, work.x + 121, work.x + work.width / 2, work.x + work.width]) {
      for (let y = work.y - 100; y <= work.y + work.height + 100; y += 7) {
        const closed = layoutHud(work, { x, y }, false);
        const open = layoutHud(work, { x, y }, true);
        assert.deepEqual(barBounds(closed), barBounds(open));
        for (const { bounds, panel, dock } of [closed, open]) {
          assert.ok(bounds.x >= work.x && bounds.y >= work.y);
          assert.ok(bounds.x + bounds.width <= work.x + work.width);
          assert.ok(bounds.y + bounds.height <= work.y + work.height);
          for (const box of [panel, dock].filter(Boolean)) {
            assert.ok(box.x >= 0 && box.y >= 0 && box.width > 0 && box.height > 0);
            assert.ok(box.x + box.width <= bounds.width && box.y + box.height <= bounds.height);
          }
        }
      }
    }
  }
});
