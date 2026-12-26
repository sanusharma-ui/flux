import test from "node:test";
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";

const module = await build({
  entryPoints: [fileURLToPath(new URL("../electron/updates.ts", import.meta.url))],
  platform: "node",
  format: "esm",
  write: false,
  bundle: true,
  external: ["electron-updater"],
});
const { startUpdates } = await import(
  "data:text/javascript;base64," + Buffer.from(module.outputFiles[0].contents).toString("base64")
);

test("update checks do not overlap, track progress, and install cleanly when ready", async () => {
  const traces = [];
  const states = [];
  const updater = new EventEmitter();
  let done;
  let calls = 0;
  let installArgs = null;

  updater.checkForUpdates = async () => {
    calls++;
    return {
      downloadPromise: new Promise((resolve) => {
        done = resolve;
      }),
    };
  };
  updater.quitAndInstall = (isSilent, isForceRunAfter) => {
    installArgs = { isSilent, isForceRunAfter };
  };

  const controls = startUpdates({
    currentVersion: "1.0.0",
    onTrace: (stage) => traces.push(stage),
    onState: (state) => states.push(state),
    updater,
  });

  try {
    assert.equal(controls.install(), false);
    const pending = controls.check();
    await controls.check();
    assert.equal(calls, 1);
    assert.equal(updater.allowDowngrade, false);
    assert.equal(updater.allowPrerelease, false);
    assert.equal(updater.disableWebInstaller, true);
    assert.equal(updater.autoDownload, true);

    updater.emit("update-available", { version: "1.0.2" });
    updater.emit("download-progress", { percent: 42.4 });
    updater.emit("download-progress", { percent: 42.1 }); // deduplicated integer percent
    updater.emit("update-downloaded", { version: "1.0.2" });
    done();
    await pending;
    await controls.check();

    assert.equal(calls, 1);
    assert.ok(traces.includes("ready_on_quit"));
    const finalState = controls.getState();
    assert.equal(finalState.status, "downloaded");
    assert.equal(finalState.availableVersion, "1.0.2");
    assert.equal(finalState.progress, 100);
    assert.equal(states.filter((s) => s.status === "downloading").length, 1);

    assert.equal(controls.install(), true);
    assert.deepEqual(installArgs, { isSilent: false, isForceRunAfter: true });
    assert.equal(controls.install(), false);
  } finally {
    controls.stop(true);
  }
  assert.equal(updater.autoInstallOnAppQuit, true);
});

test("offline startup can recover and a locked backend defers install", async () => {
  const updater = new EventEmitter();
  let calls = 0;
  updater.checkForUpdates = async () => {
    calls++;
    if (calls === 1) {
      throw new Error("offline");
    }
    updater.emit("update-not-available");
    return { downloadPromise: Promise.resolve() };
  };
  updater.quitAndInstall = () => {};

  const controls = startUpdates({
    currentVersion: "1.0.0",
    onTrace: () => {},
    updater,
  });

  try {
    updater.emit("error", new Error("network"));
    const firstState = await controls.check();
    assert.equal(firstState.status, "error");
    const recoveredState = await controls.check();
    assert.equal(recoveredState.status, "up-to-date");
  } finally {
    controls.stop(false);
  }

  await controls.check();
  assert.equal(calls, 2);
  assert.equal(updater.autoInstallOnAppQuit, false);
});
