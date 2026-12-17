import { contextBridge, ipcRenderer } from "electron";
import type { ActionPoint, FluxBridgeApi, FluxSettings, FluxSnapshot } from "../src/shared/types";

const api: FluxBridgeApi = {
  getSnapshot: () => ipcRenderer.invoke("flux:get-snapshot"),
  sendChat: (text: string) => ipcRenderer.invoke("flux:send-chat", text),
  triggerAction: (action) => ipcRenderer.invoke("flux:action", action),
  setPaused: (paused: boolean) => ipcRenderer.invoke("flux:set-paused", paused),
  emergencyStop: () => ipcRenderer.invoke("flux:emergency-stop"),
  terminateApp: () => ipcRenderer.invoke("flux:terminate"),
  setExpanded: (expanded: boolean) => ipcRenderer.invoke("flux:set-expanded", expanded),
  setAuraPreview: (active: boolean) => ipcRenderer.invoke("flux:set-aura-preview", active),
  updateSettings: (patch: Partial<FluxSettings>) => ipcRenderer.invoke("flux:update-settings", patch),
  nudgeVertical: (deltaPx: number) => ipcRenderer.invoke("flux:nudge-vertical", deltaPx),
  moveWindow: (dx: number, dy: number) => ipcRenderer.invoke("flux:move-window", dx, dy),
  clearMessages: () => ipcRenderer.invoke("flux:clear-messages"),
  getBackendConfig: () => ipcRenderer.invoke("flux:get-backend-config"),
  saveBackendConfig: (values) => ipcRenderer.invoke("flux:save-backend-config", values),
  testBackendKeys: () => ipcRenderer.invoke("flux:test-backend-keys"),
  onSnapshot: (listener) => {
    const wrapped = (_event: Electron.IpcRendererEvent, snapshot: FluxSnapshot) => listener(snapshot);
    ipcRenderer.on("flux:snapshot", wrapped);
    return () => ipcRenderer.removeListener("flux:snapshot", wrapped);
  },
  onFocusComposer: (listener) => {
    const wrapped = () => listener();
    ipcRenderer.on("flux:focus-composer", wrapped);
    return () => ipcRenderer.removeListener("flux:focus-composer", wrapped);
  },
  onSpeechReply: (listener) => {
    const wrapped = (_event: Electron.IpcRendererEvent, text: string) => listener(text);
    ipcRenderer.on("flux:speech-reply", wrapped);
    return () => ipcRenderer.removeListener("flux:speech-reply", wrapped);
  },
  onActionPoint: (listener) => {
    const wrapped = (_event: Electron.IpcRendererEvent, point: ActionPoint) => listener(point);
    ipcRenderer.on("flux:action-point", wrapped);
    return () => ipcRenderer.removeListener("flux:action-point", wrapped);
  },
};

contextBridge.exposeInMainWorld("fluxApi", api);
