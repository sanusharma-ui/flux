export type DockEdge = "right" | "left";

export type AuraTheme = "amber" | "electric" | "neon" | "aurora" | "prism" | "crimson";

export type FluxStatus =
  | "connecting"
  | "idle"
  | "listening"
  | "thinking"
  | "working"
  | "paused"
  | "error"
  | "offline";

export type MessageRole = "user" | "flux" | "system";

export interface ChatMessage {
  id: string;
  role: MessageRole;
  text: string;
  timestamp: number;
}

export interface FluxSettings {
  dockEdge: DockEdge;
  alwaysOnTop: boolean;
  screenAuraEnabled: boolean;
  auraTheme: AuraTheme;
  voiceReplies: boolean;
  soundCues: boolean;
  verticalRatio: number;
  windowX?: number;
  windowY?: number;
}

export interface FluxSnapshot {
  status: FluxStatus;
  connected: boolean;
  paused: boolean;
  telegramConnected: boolean;
  expanded: boolean;
  auraActive: boolean;
  auraPreview: boolean;
  settings: FluxSettings;
  messages: ChatMessage[];
}

export interface ActionPoint {
  id: string;
  x: number; // 0..1000 normalized
  y: number; // 0..1000 normalized
  tool: string;
  timestamp: number;
}

export interface FluxBridgeApi {
  getSnapshot: () => Promise<FluxSnapshot>;
  sendChat: (text: string) => Promise<boolean>;
  triggerAction: (action: "listen" | "weather" | "telegram" | "settings") => Promise<boolean>;
  setPaused: (paused: boolean) => Promise<void>;
  emergencyStop: () => Promise<void>;
  terminateApp: () => Promise<void>;
  setExpanded: (expanded: boolean) => Promise<void>;
  setAuraPreview: (active: boolean) => Promise<void>;
  updateSettings: (patch: Partial<FluxSettings>) => Promise<FluxSettings>;
  nudgeVertical: (deltaPx: number) => Promise<void>;
  moveWindow: (dx: number, dy: number) => Promise<void>;
  clearMessages: () => Promise<void>;
  onSnapshot: (listener: (snapshot: FluxSnapshot) => void) => () => void;
  onFocusComposer: (listener: () => void) => () => void;
  onSpeechReply: (listener: (text: string) => void) => () => void;
  onActionPoint: (listener: (point: ActionPoint) => void) => () => void;
}

declare global {
  interface Window {
    fluxApi: FluxBridgeApi;
  }
}
