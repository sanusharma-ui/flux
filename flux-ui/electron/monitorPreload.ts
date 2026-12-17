import { contextBridge, ipcRenderer } from "electron";
import type { FluxMonitorApi, FluxSnapshot, TraceEvent } from "../src/shared/types";

const api: FluxMonitorApi = {
  getHistory: () => ipcRenderer.invoke("flux:monitor-get-history"),
  getSnapshot: () => ipcRenderer.invoke("flux:get-snapshot"),
  clearHistory: () => ipcRenderer.invoke("flux:monitor-clear-history"),
  exportPdfReport: () => ipcRenderer.invoke("flux:monitor-export-pdf"),
  onTrace: (listener) => {
    const wrapped = (_event: Electron.IpcRendererEvent, trace: TraceEvent) => listener(trace);
    ipcRenderer.on("flux:trace", wrapped);
    return () => ipcRenderer.removeListener("flux:trace", wrapped);
  },
  onSnapshot: (listener) => {
    const wrapped = (_event: Electron.IpcRendererEvent, snapshot: FluxSnapshot) => listener(snapshot);
    ipcRenderer.on("flux:snapshot", wrapped);
    return () => ipcRenderer.removeListener("flux:snapshot", wrapped);
  },
};

contextBridge.exposeInMainWorld("fluxMonitorApi", api);
