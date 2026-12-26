import type { HudLayout } from "./hudLayout";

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

export type UpdateStatus =
  | "idle"
  | "checking"
  | "available"
  | "downloading"
  | "downloaded"
  | "up-to-date"
  | "error"
  | "unsupported";

export interface UpdateState {
  supported: boolean;
  currentVersion: string;
  status: UpdateStatus;
  availableVersion?: string;
  progress?: number;
  error?: string;
  lastCheckedAt?: number;
}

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
  onboardingComplete?: boolean;
  windowX?: number;
  windowY?: number;
}

export interface FluxSnapshot {
  status: FluxStatus;
  connected: boolean;
  paused: boolean;
  telegramConnected: boolean;
  liveActive: boolean;
  liveMuted: boolean;
  expanded: boolean;
  auraActive: boolean;
  auraPreview: boolean;
  settings: FluxSettings;
  messages: ChatMessage[];
  updateState: UpdateState;
}

export interface ActionPoint {
  id: string;
  x: number; // 0..1000 normalized
  y: number; // 0..1000 normalized
  tool: string;
  timestamp: number;
}

export interface GuidanceHighlight {
  id: string;
  x: number; // 0..1000 normalized center X
  y: number; // 0..1000 normalized center Y
  width: number; // 0..1000 normalized width
  height: number; // 0..1000 normalized height
  label: string;
  duration: number;
  timestamp: number;
}

export type VisionProvider = "auto" | "nvidia" | "gemini";

export interface BackendConfig {
  visionProvider: VisionProvider;
  nvidiaApiKey: string;
  nvidiaModel: string;
  geminiApiKey: string;
  geminiModel: string;
  geminiLiveModel: string;
  groqApiKey: string;
  groqModel: string;
  whisperModel: string;
  whisperLanguage: string;
  openweatherApiKey: string;
  defaultCity: string;
  mouseTakeoverGuard: boolean;
  confirmSensitive: boolean;
  nvidiaConfigured: boolean;
  geminiConfigured: boolean;
  groqConfigured: boolean;
}

export interface SaveConfigResult {
  ok: boolean;
  message: string;
}

export interface KeysTestResult {
  ok: boolean;
  nvidia?: string;
  gemini?: string;
  groq?: string;
  detail: string;
}

export type TraceCategory = "VOICE" | "AI" | "LIVE" | "OS" | "IPC" | "ERROR";

export type TraceLevel = "info" | "ok" | "warn" | "error";

export interface TraceEvent {
  seq?: number;
  type: "trace";
  category: TraceCategory;
  level: TraceLevel;
  stage: string;
  detail: string;
  meta?: Record<string, unknown>;
  ts: number;
}

export interface PdfExportResult {
  ok: boolean;
  path?: string;
  cancelled?: boolean;
  error?: string;
}

export interface FluxMonitorApi {
  getHistory: () => Promise<TraceEvent[]>;
  getSnapshot: () => Promise<FluxSnapshot>;
  clearHistory: () => Promise<void>;
  exportPdfReport: () => Promise<PdfExportResult>;
  onTrace: (listener: (event: TraceEvent) => void) => () => void;
  onSnapshot: (listener: (snapshot: FluxSnapshot) => void) => () => void;
}

export interface FluxBridgeApi {
  getSnapshot: () => Promise<FluxSnapshot>;
  sendChat: (text: string) => Promise<boolean>;
  triggerAction: (action: "listen" | "weather" | "telegram" | "settings") => Promise<boolean>;
  toggleLive: () => Promise<void>;
  setLiveMuted: (muted: boolean) => Promise<void>;
  setPaused: (paused: boolean) => Promise<void>;
  emergencyStop: () => Promise<void>;
  terminateApp: () => Promise<void>;
  setExpanded: (expanded: boolean) => Promise<void>;
  setAuraPreview: (active: boolean) => Promise<void>;
  updateSettings: (patch: Partial<FluxSettings>) => Promise<FluxSettings>;
  nudgeVertical: (deltaPx: number) => Promise<void>;
  onHudLayout: (listener: (layout: HudLayout) => void) => () => void;
  setDockRevealed: (revealed: boolean) => void;
  moveWindow: (dx: number, dy: number) => Promise<void>;
  clearMessages: () => Promise<void>;
  openMonitor: () => Promise<void>;
  openWelcome: () => Promise<void>;
  completeOnboarding: () => Promise<void>;
  getBackendConfig: () => Promise<BackendConfig | null>;
  saveBackendConfig: (values: Partial<BackendConfig>) => Promise<SaveConfigResult>;
  testBackendKeys: () => Promise<KeysTestResult>;
  listNvidiaModels: (apiKey?: string) => Promise<string[]>;
  checkForUpdates: () => Promise<UpdateState>;
  installUpdate: () => Promise<boolean>;
  onSnapshot: (listener: (snapshot: FluxSnapshot) => void) => () => void;
  onFocusComposer: (listener: () => void) => () => void;
  onSpeechReply: (listener: (text: string) => void) => () => void;
  onActionPoint: (listener: (point: ActionPoint) => void) => () => void;
  onGuidanceHighlight: (listener: (highlight: GuidanceHighlight) => void) => () => void;
  onGuidanceClear: (listener: () => void) => () => void;
}

declare global {
  interface Window {
    fluxApi: FluxBridgeApi;
    fluxMonitorApi?: FluxMonitorApi;
  }
}
