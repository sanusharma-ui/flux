import type React from "react";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { Box } from "../shared/hudLayout";
import type { FluxSettings, FluxSnapshot, FluxStatus } from "../shared/types";
import { ApiKeysView } from "./ApiKeysView";
import { MessageContent } from "./MessageContent";
import { SettingsMenu } from "./SettingsMenu";

interface ExpandedPanelProps {
  panel: Box;
  settingsOpen: boolean;
  setSettingsOpen: React.Dispatch<React.SetStateAction<boolean>>;
  keysOpen: boolean;
  setKeysOpen: (open: boolean) => void;
  snapshot: FluxSnapshot;
  composerRef: React.RefObject<HTMLTextAreaElement | null>;
  onSendChat: (text: string) => void;
  onAction: (action: "listen" | "weather" | "telegram" | "settings") => void;
  onToggleLive: () => void;
  onToggleLiveMute: () => void;
  onTogglePause: () => void;
  onEmergencyStop: () => void;
  onToggleAuraPreview: () => void;
  onUpdateSettings: (patch: Partial<FluxSettings>) => void;
  onCollapse: () => void;
  onClearMessages: () => void;
  onOpenMonitor: () => void;
  onOpenWelcome?: () => void;
  onCheckForUpdates: () => void;
  onInstallUpdate: () => void;
  onTerminate: () => void;
}

const STATUS_META: Record<FluxStatus, { label: string; tone: "idle" | "accent" | "paused" | "red" }> = {
  connecting: { label: "Connecting", tone: "accent" },
  idle: { label: "Ready", tone: "idle" },
  listening: { label: "Listening", tone: "accent" },
  thinking: { label: "Thinking", tone: "accent" },
  working: { label: "Working", tone: "accent" },
  paused: { label: "Paused", tone: "paused" },
  error: { label: "Error", tone: "red" },
  offline: { label: "Offline", tone: "paused" },
};

const STARTER_PROMPTS: { label: string; action: "chat" | "weather" | "live"; text?: string }[] = [
  { label: "What's on my screen?", action: "chat", text: "What is on my screen right now?" },
  { label: "Check weather", action: "weather" },
  { label: "Open YouTube", action: "chat", text: "Open YouTube" },
  { label: "Start Live Mode", action: "live" },
];

const WAVE_BARS = [0, 1, 2, 3, 4, 5, 6, 7, 8];

function formatTime(ts: number): string {
  return new Date(ts).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

function CopyMessageButton({ text, role }: { text: string; role: "user" | "flux" }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const [announcement, setAnnouncement] = useState("");
  const timerRef = useRef<number | null>(null);
  const lastAnnouncementRef = useRef("");

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    };
  }, []);

  const handleCopy = useCallback(async () => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }

    let ok = false;
    try {
      await navigator.clipboard.writeText(text);
      ok = true;
    } catch {
      ok = false;
    }

    let msg = ok ? "Copied" : "Copy failed";
    if (msg === lastAnnouncementRef.current) msg += "\u00A0";
    lastAnnouncementRef.current = msg;

    setState(ok ? "copied" : "failed");
    setAnnouncement("");
    requestAnimationFrame(() => setAnnouncement(msg));

    timerRef.current = window.setTimeout(() => {
      setState("idle");
      setAnnouncement("");
      timerRef.current = null;
    }, 1800);
  }, [text]);

  return (
    <span className="copy-wrap">
      <button
        type="button"
        className="copy-btn"
        data-copied={state === "copied" ? "" : undefined}
        data-failed={state === "failed" ? "" : undefined}
        aria-label={role === "flux" ? "Copy FLUX reply" : "Copy your message"}
        title="Copy message"
        onClick={() => void handleCopy()}
      >
        {state === "copied" ? (
          <svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M3.5 8.5l3 3 6-6.5" />
          </svg>
        ) : (
          <svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <rect x="5.5" y="5.5" width="7.5" height="7.5" rx="1.6" />
            <path d="M10.5 5.5V4.2A1.2 1.2 0 0 0 9.3 3H4.2A1.2 1.2 0 0 0 3 4.2v5.1a1.2 1.2 0 0 0 1.2 1.2h1.3" />
          </svg>
        )}
      </button>
      <span className={`copy-tip ${state !== "idle" ? "is-visible" : ""}`} role="status">
        {announcement}
      </span>
    </span>
  );
}

export function ExpandedPanel({
  panel,
  settingsOpen,
  setSettingsOpen,
  keysOpen,
  setKeysOpen,
  snapshot,
  composerRef,
  onSendChat,
  onAction,
  onToggleLive,
  onToggleLiveMute,
  onTogglePause,
  onEmergencyStop,
  onToggleAuraPreview,
  onUpdateSettings,
  onCollapse,
  onClearMessages,
  onOpenMonitor,
  onOpenWelcome,
  onCheckForUpdates,
  onInstallUpdate,
  onTerminate,
}: ExpandedPanelProps) {
  const [input, setInput] = useState("");
  const feedEndRef = useRef<HTMLDivElement | null>(null);
  const composerId = useId();

  const isBusy =
    !snapshot.paused &&
    (snapshot.status === "thinking" || snapshot.status === "working" || snapshot.status === "connecting");
  const isListening = snapshot.status === "listening";
  const showVoiceBar = snapshot.liveActive || isListening;

  useEffect(() => {
    feedEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [snapshot.messages.length, isBusy]);

  const submit = () => {
    const trimmed = input.trim();
    if (!trimmed || snapshot.paused) return;
    setInput("");
    onSendChat(trimmed);
  };

  const handleFormSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    submit();
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      // IME-safe check: ignore Enter confirming an active composition
      if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) {
        return;
      }
      submit();
    } else if (event.key === "Escape") {
      event.preventDefault();
      if (settingsOpen) setSettingsOpen(false);
      else onCollapse();
    }
  };

  const handleStarterClick = (starter: (typeof STARTER_PROMPTS)[number]) => {
    if (snapshot.paused || !snapshot.connected) return;
    if (starter.action === "weather") {
      onAction("weather");
    } else if (starter.action === "live") {
      onToggleLive();
    } else if (starter.text) {
      onSendChat(starter.text);
    }
  };

  const meta = snapshot.liveActive
    ? { label: "Live", tone: "accent" as const }
    : STATUS_META[snapshot.status];

  return (
    <section
      className={`panel ${isBusy ? "panel--busy" : ""} ${snapshot.liveActive ? "panel--live" : ""}`}
      style={{ left: panel.x, top: panel.y, width: panel.width, height: panel.height }}
      aria-label="FLUX Assistant"
    >
      {/* Top specular rim + ambient sci-fi glow */}
      <div className="panel-rim" aria-hidden="true" />
      <div className="panel-ambient" aria-hidden="true" />

      {/* 46px Draggable Header */}
      <header className="panel-header">
        <div className="header-left">
          <span className="brand-emblem" aria-hidden="true">
            <svg viewBox="0 0 18 18" width="15" height="15">
              <path
                d="M9 1.6L15.4 9L9 16.4L2.6 9Z"
                fill="var(--accent-soft)"
                stroke="var(--accent)"
                strokeWidth="1.5"
                strokeLinejoin="round"
              />
              <circle cx="9" cy="9" r="2.1" fill="var(--accent)" />
            </svg>
          </span>
          <span className="wordmark">FLUX</span>
          <span className={`status-chip status-chip--${meta.tone} ${snapshot.liveActive || isBusy ? "status-chip--live" : ""}`}>
            <span className="status-chip-dot" />
            {meta.label}
          </span>
        </div>

        <div className="header-controls">
          <button
            type="button"
            className={`hdr-icon-btn ${snapshot.paused ? "is-amber" : ""}`}
            onClick={onTogglePause}
            title={snapshot.paused ? "Resume FLUX" : "Pause FLUX"}
            aria-label={snapshot.paused ? "Resume FLUX" : "Pause FLUX"}
          >
            {snapshot.paused ? (
              <svg viewBox="0 0 18 18" width="14" height="14" fill="currentColor" aria-hidden="true">
                <path d="M5.2 3.8L14.2 9l-9 5.2V3.8Z" />
              </svg>
            ) : (
              <svg viewBox="0 0 18 18" width="14" height="14" fill="currentColor" aria-hidden="true">
                <rect x="4.5" y="3.8" width="2.8" height="10.4" rx="0.9" />
                <rect x="10.7" y="3.8" width="2.8" height="10.4" rx="0.9" />
              </svg>
            )}
          </button>

          <button
            type="button"
            className="hdr-icon-btn hdr-icon-btn--stop"
            onClick={onEmergencyStop}
            title="Emergency Stop (Ctrl+Shift+X)"
            aria-label="Emergency Stop"
          >
            <svg viewBox="0 0 18 18" width="13" height="13" fill="currentColor" aria-hidden="true">
              <rect x="4" y="4" width="10" height="10" rx="2.2" />
            </svg>
          </button>

          <button
            type="button"
            className="hdr-icon-btn"
            onClick={onCollapse}
            title="Collapse to HUD (Esc)"
            aria-label="Collapse to HUD"
          >
            <svg viewBox="0 0 18 18" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" aria-hidden="true">
              <path d="M4.5 9h9" />
            </svg>
          </button>

          <button
            type="button"
            data-settings-trigger="true"
            className={`hdr-icon-btn ${settingsOpen ? "is-active" : ""}`}
            onClick={() => setSettingsOpen((prev) => !prev)}
            title="Settings, Screen Aura & Quit"
            aria-label="Settings menu"
            aria-haspopup="menu"
            aria-expanded={settingsOpen}
          >
            <svg viewBox="0 0 18 18" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.55" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <circle cx="9" cy="9" r="2.4" />
              <path d="M14.4 9a5.4 5.4 0 0 0-.1-.9l1.4-1-1.3-2.2-1.6.6a5.4 5.4 0 0 0-1.5-.9l-.2-1.7H8l-.3 1.7a5.4 5.4 0 0 0-1.5.9l-1.6-.6-1.3 2.2 1.4 1a5.4 5.4 0 0 0 0 1.8l-1.4 1 1.3 2.2 1.6-.6a5.4 5.4 0 0 0 1.5.9l.3 1.7h2.5l.3-1.7a5.4 5.4 0 0 0 1.5-.9l1.6.6 1.3-2.2-1.4-1c.1-.3.1-.6.1-.9Z" />
            </svg>
          </button>
        </div>
      </header>

      {settingsOpen && (
        <SettingsMenu
          settings={snapshot.settings}
          updateState={snapshot.updateState}
          auraPreview={snapshot.auraPreview}
          connected={snapshot.connected}
          hasMessages={snapshot.messages.length > 0}
          onToggleAura={onToggleAuraPreview}
          onUpdateSettings={onUpdateSettings}
          onOpenApiKeys={() => setKeysOpen(true)}
          onOpenMonitor={onOpenMonitor}
          onOpenWelcome={onOpenWelcome}
          onOpenBackendSettings={() => onAction("settings")}
          onCheckForUpdates={onCheckForUpdates}
          onInstallUpdate={onInstallUpdate}
          onClearMessages={onClearMessages}
          onQuit={onTerminate}
          onClose={() => setSettingsOpen(false)}
        />
      )}

      {(snapshot.updateState.status === "available" ||
        snapshot.updateState.status === "downloading" ||
        snapshot.updateState.status === "downloaded") && (
        <div className="update-banner" role="status" aria-live="polite">
          <span className="update-banner-text">
            {snapshot.updateState.status === "downloaded"
              ? `Update v${snapshot.updateState.availableVersion ?? "latest"} ready`
              : snapshot.updateState.status === "downloading"
                ? `Downloading v${snapshot.updateState.availableVersion ?? "latest"} (${snapshot.updateState.progress ?? 0}%)`
                : `Update v${snapshot.updateState.availableVersion ?? "latest"} found`}
          </span>
          {snapshot.updateState.status === "downloaded" && (
            <button type="button" className="update-banner-btn" onClick={onInstallUpdate}>
              Restart &amp; Update
            </button>
          )}
        </div>
      )}

      {keysOpen ? (
        <ApiKeysView
          connected={snapshot.connected}
          onClose={() => setKeysOpen(false)}
          onOpenAdvancedTelegram={() => onAction("settings")}
        />
      ) : (
        <>
          {/* Scrollable Chat Log */}
          <div className="chat-log" role="log" aria-live="polite" aria-label="FLUX chat log">
            {snapshot.messages.every(message => message.role === "system") && !isBusy && (
              <div className="chat-empty">
                <div className="empty-core" aria-hidden="true">
                  <svg viewBox="0 0 56 56" width="52" height="52" className="empty-core-svg">
                    <circle cx="28" cy="28" r="23" className="empty-core-track" />
                    <circle
                      cx="28"
                      cy="28"
                      r="23"
                      className="empty-core-arc"
                      strokeDasharray="34 112"
                      strokeLinecap="round"
                    />
                    <path
                      className="empty-core-diamond"
                      d="M28 15L37 28L28 41L19 28Z"
                    />
                    <circle cx="28" cy="28" r="3.2" className="empty-core-dot" />
                  </svg>
                </div>
                <span className="chat-empty-title">How can I help?</span>
                <span className="chat-empty-hint">
                  Type a message or speak in English or Hinglish.
                </span>
                <div className="starter-grid" role="group" aria-label="Suggested commands">
                  {STARTER_PROMPTS.map((item) => (
                    <button
                      key={item.label}
                      type="button"
                      className="starter-chip"
                      disabled={snapshot.paused || !snapshot.connected}
                      onClick={() => handleStarterClick(item)}
                    >
                      <span className="starter-chip-glyph" aria-hidden="true">&#x2726;</span>
                      <span>{item.label}</span>
                    </button>
                  ))}
                </div>
              </div>
            )}
            {snapshot.messages.map((msg) =>
              msg.role === "system" ? (
                <div key={msg.id} className="sys-line" title={msg.text}>
                  <span className="sys-time">{formatTime(msg.timestamp)}</span>
                  <span className="sys-dot" aria-hidden="true">&middot;</span>
                  <span className="sys-text">{msg.text}</span>
                </div>
              ) : (
                <div key={msg.id} className={`bubble-row bubble-row--${msg.role}`}>
                  <div className={`bubble bubble--${msg.role}`}>
                    <div className="bubble-top">
                      <span className="bubble-sender">
                        {msg.role === "flux" ? "FLUX" : "YOU"}
                      </span>
                      <CopyMessageButton text={msg.text} role={msg.role} />
                    </div>
                    <MessageContent text={msg.text} />
                    <time className="bubble-time">{formatTime(msg.timestamp)}</time>
                  </div>
                </div>
              )
            )}

            {isBusy && (
              <div className="bubble-row bubble-row--flux" aria-live="polite">
                <div className="bubble bubble--flux bubble--thinking">
                  <div className="thinking-bars" aria-hidden="true">
                    <span />
                    <span />
                    <span />
                  </div>
                  <span className="thinking-label">
                    {snapshot.status === "connecting"
                      ? "Connecting to FLUX core..."
                      : snapshot.status === "working"
                        ? "Operating desktop..."
                        : "Thinking..."}
                  </span>
                </div>
              </div>
            )}

            <div ref={feedEndRef} />
          </div>

          {/* Bottom Controls: Optional Live Waveform + Chip Strip + Unified Composer */}
          <footer className="panel-footer">
            {showVoiceBar && (
              <div
                className={`voice-bar ${snapshot.liveMuted ? "voice-bar--muted" : ""}`}
                role="status"
                aria-label={
                  snapshot.liveActive
                    ? snapshot.liveMuted
                      ? "Live mode active, microphone muted"
                      : "Live mode active, listening"
                    : "Listening for voice command"
                }
              >
                <div className="voice-bar-left">
                  <span className="voice-bar-dot" aria-hidden="true" />
                  <span className="voice-bar-label">
                    {snapshot.liveActive
                      ? snapshot.liveMuted
                        ? "LIVE · MIC MUTED"
                        : "LIVE · VISION + VOICE"
                      : "LISTENING · SPEAK NOW"}
                  </span>
                </div>
                <div className="voice-wave" aria-hidden="true">
                  {WAVE_BARS.map((bar) => (
                    <span
                      key={bar}
                      className="voice-wave-bar"
                      style={{ ["--bar-i" as string]: bar }}
                    />
                  ))}
                </div>
              </div>
            )}

            <div className="chip-strip" role="toolbar" aria-label="Quick actions">
              <button
                type="button"
                className={`quick-chip ${snapshot.liveActive ? "is-amber is-live" : ""}`}
                onClick={onToggleLive}
                disabled={(!snapshot.liveActive && snapshot.paused) || !snapshot.connected}
                title="Toggle Skydive Live Video + Voice Mode"
                aria-pressed={snapshot.liveActive}
              >
                <span className={`chip-dot ${snapshot.liveActive ? "is-live" : ""}`} />
                {snapshot.liveActive ? "Live ON" : "Live"}
              </button>

              <button
                type="button"
                className={`quick-chip ${isListening ? "is-amber" : ""}`}
                onClick={() => onAction("listen")}
                disabled={snapshot.paused || !snapshot.connected}
                title="Record a 6-second voice command"
              >
                <svg viewBox="0 0 14 14" width="11" height="11" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <rect x="4.8" y="1.6" width="4.4" height="6.8" rx="2.2" />
                  <path d="M3.2 6.8a3.8 3.8 0 0 0 7.6 0M7 10.6v1.8" />
                </svg>
                Listen
              </button>

              <button
                type="button"
                className="quick-chip"
                onClick={() => onAction("weather")}
                disabled={snapshot.paused || !snapshot.connected}
                title="Get weather for your default city"
              >
                <svg viewBox="0 0 14 14" width="11" height="11" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <circle cx="7" cy="7" r="2.5" />
                  <path d="M7 1.5v1.3M7 11.2v1.3M1.5 7h1.3M11.2 7h1.3M3.1 3.1l.9.9M10 10l.9.9M10.9 3.1l-.9.9M4 10l-.9.9" />
                </svg>
                Weather
              </button>

              <button
                type="button"
                className={`quick-chip ${snapshot.telegramConnected ? "is-amber" : ""}`}
                onClick={() => onAction("telegram")}
                disabled={!snapshot.connected}
                title="Connect or disconnect Telegram remote control"
              >
                <span className={`chip-dot ${snapshot.telegramConnected ? "is-on" : ""}`} />
                Telegram
              </button>

              <button
                type="button"
                className="quick-chip"
                onClick={() => setKeysOpen(true)}
                title="Setup Gemini & Groq API keys"
              >
                <svg viewBox="0 0 14 14" width="11" height="11" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <circle cx="5" cy="7" r="2.5" />
                  <path d="M7.5 7h5M10.5 7v1.8M12.2 7v1.4" />
                </svg>
                Keys
              </button>

              <button
                type="button"
                className="quick-chip"
                onClick={onOpenMonitor}
                title="Open A-to-Z Activity Monitor"
              >
                <svg viewBox="0 0 14 14" width="11" height="11" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M1.5 7.5h2.3l1.6-4 2.8 7 1.7-3h2.6" />
                </svg>
                Log
              </button>
            </div>

            <form className="input-shell" onSubmit={handleFormSubmit}>
              {snapshot.liveActive ? (
                <button
                  type="button"
                  className={`input-icon-btn ${snapshot.liveMuted ? "is-muted" : "is-live-mic"}`}
                  onClick={onToggleLiveMute}
                  disabled={snapshot.paused || !snapshot.connected}
                  title={snapshot.liveMuted ? "Unmute Live microphone" : "Mute Live microphone"}
                  aria-label={snapshot.liveMuted ? "Unmute Live microphone" : "Mute Live microphone"}
                  aria-pressed={snapshot.liveMuted}
                >
                  {snapshot.liveMuted ? (
                    <svg viewBox="0 0 18 18" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M6.5 4.7a2.5 2.5 0 0 1 5 0v3.5" />
                      <path d="M6.5 8.1a2.5 2.5 0 0 0 3.7 2.2" />
                      <path d="M4.2 8.8a4.8 4.8 0 0 0 7.6 3.9" />
                      <path d="M9 13.6v2.2M6.8 15.8h4.4" />
                      <path d="M2.6 2.6l12.8 12.8" />
                    </svg>
                  ) : (
                    <svg viewBox="0 0 18 18" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <rect x="6.5" y="2.2" width="5" height="8.4" rx="2.5" />
                      <path d="M4.2 8.8a4.8 4.8 0 0 0 9.6 0" />
                      <path d="M9 13.6v2.2M6.8 15.8h4.4" />
                    </svg>
                  )}
                </button>
              ) : (
                <button
                  type="button"
                  className={`input-icon-btn ${isListening ? "is-listening" : ""}`}
                  onClick={() => onAction("listen")}
                  disabled={snapshot.paused || !snapshot.connected}
                  title="Voice input (Listen 6s)"
                  aria-label="Start 6-second voice input"
                >
                  <svg viewBox="0 0 18 18" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <rect x="6.5" y="2.2" width="5" height="8.4" rx="2.5" />
                    <path d="M4.2 8.8a4.8 4.8 0 0 0 9.6 0" />
                    <path d="M9 13.6v2.2M6.8 15.8h4.4" />
                  </svg>
                </button>
              )}

              <label htmlFor={composerId} className="visually-hidden">
                Message FLUX
              </label>
              <textarea
                id={composerId}
                ref={composerRef}
                className="input-field"
                rows={1}
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder={
                  snapshot.paused
                    ? "Paused — click Resume..."
                    : snapshot.liveActive
                      ? "Live active — speak or type..."
                      : "Message FLUX..."
                }
                disabled={snapshot.paused}
              />

              <button
                type="submit"
                className="input-icon-btn input-icon-btn--send"
                disabled={snapshot.paused || !input.trim()}
                title="Send (Enter)"
                aria-label="Send message"
              >
                <svg viewBox="0 0 18 18" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.85" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M3.5 9h10.8M9.8 4.5L14.5 9l-4.7 4.5" />
                </svg>
              </button>
            </form>
          </footer>
        </>
      )}
    </section>
  );
}
