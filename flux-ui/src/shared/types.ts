export type DockEdge = "right" | "left";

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
  voiceReplies: boolean;
  soundCues: boolean;
  verticalRatio: number; // 0.1 to 0.9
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
  clearMessages: () => Promise<void>;
  onSnapshot: (listener: (snapshot: FluxSnapshot) => void) => () => void;
  onFocusComposer: (listener: () => void) => () => void;
  onSpeechReply: (listener: (text: string) => void) => () => void;
}

declare global {
  interface Window {
    fluxApi: FluxBridgeApi;
  }
}
