import { build } from "esbuild";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

await build({
  entryPoints: [
    path.join(root, "electron/main.ts"),
    path.join(root, "electron/preload.ts"),
    path.join(root, "electron/monitorPreload.ts"),
  ],
  outdir: path.join(root, "dist-electron"),
  bundle: true,
  platform: "node",
  format: "cjs",
  target: "node22",
  external: ["electron", "electron-updater"],
  outExtension: { ".js": ".cjs" },
  sourcemap: false,
});

console.log("[flux-ui] Built Electron main & preload bundles.");
