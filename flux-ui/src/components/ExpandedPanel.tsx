import type React from "react";
import { useEffect, useRef, useState } from "react";
import type { FluxSettings, FluxSnapshot, FluxStatus } from "../shared/types";
import { ApiKeysView } from "./ApiKeysView";
import { SettingsMenu } from "./SettingsMenu";

interface ExpandedPanelProps {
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
  onTerminate: () => void;
}

const STATUS_META: Record<FluxStatus, { label: string; tone: "idle" | "amber" | "paused" | "red" }> = {
  connecting: { label: "Working", tone: "amber" },
  idle: { label: "Idle", tone: "idle" },
  listening: { label: "Listening", tone: "amber" },
  thinking: { label: "Working", tone: "amber" },
  working: { label: "Working", tone: "amber" },
  paused: { label: "Paused", tone: "paused" },
  error: { label: "Error", tone: "red" },
  offline: { label: "Offline", tone: "paused" },
};

function formatTime(ts: number): string {
  return new Date(ts).toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export function ExpandedPanel({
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
  onTerminate,
}: ExpandedPanelProps) {
  const [input, setInput] = useState("");
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [keysOpen, setKeysOpen] = useState(false);
  const feedEndRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    feedEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [snapshot.messages.length]);

  const submit = () => {
    const trimmed = input.trim();
    if (!trimmed) return;
    setInput("");
    onSendChat(trimmed);
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submit();
    } else if (event.key === "Escape") {
      event.preventDefault();
      if (settingsOpen) setSettingsOpen(false);
      else onCollapse();
    }
  };

  const meta = snapshot.liveActive
    ? { label: "Live", tone: "amber" as const }
    : STATUS_META[snapshot.status];
  const isListening = snapshot.status === "listening";

  return (
    <section className="panel" aria-label="FLUX Assistant">
      {/* 44px Draggable Header */}
      <header className="panel-header">
        <div className="header-left">
          <span className="wordmark">FLUX</span>
          <span className={`status-chip status-chip--${meta.tone} ${snapshot.liveActive ? "status-chip--live" : ""}`}>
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
              <rect x="4" y="4" width="10" height="10" rx="2" />
            </svg>
          </button>

          <button
            type="button"
            className="hdr-icon-btn"
            onClick={onCollapse}
            title="Collapse to orb (Esc)"
            aria-label="Collapse to orb"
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
          auraPreview={snapshot.auraPreview}
          connected={snapshot.connected}
          hasMessages={snapshot.messages.length > 0}
          onToggleAura={onToggleAuraPreview}
          onUpdateSettings={onUpdateSettings}
          onOpenApiKeys={() => setKeysOpen(true)}
          onOpenMonitor={onOpenMonitor}
          onOpenBackendSettings={() => onAction("settings")}
          onClearMessages={onClearMessages}
          onQuit={onTerminate}
          onClose={() => setSettingsOpen(false)}
        />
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
            {snapshot.messages.length === 0 ? (
              <div className="chat-empty">
                <span className="chat-empty-title">Ready</span>
                <span className="chat-empty-hint">Type a command or say &ldquo;Hey Flux&rdquo;</span>
              </div>
            ) : (
              snapshot.messages.map((msg) =>
                msg.role === "system" ? (
                  <div key={msg.id} className="sys-line" title={msg.text}>
                    {formatTime(msg.timestamp)} &middot; {msg.text}
                  </div>
                ) : (
                  <div key={msg.id} className={`bubble-row bubble-row--${msg.role}`}>
                    <div className={`bubble bubble--${msg.role}`}>
                      <p className="bubble-text">{msg.text}</p>
                      <time className="bubble-time">{formatTime(msg.timestamp)}</time>
                    </div>
                  </div>
                )
              )
            )}
            <div ref={feedEndRef} />
          </div>

          {/* Bottom Controls: Single Chip Row + Unified Input Row */}
          <footer className="panel-footer">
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
                Listen (6s)
              </button>

              <button
                type="button"
                className="quick-chip"
                onClick={() => onAction("weather")}
                disabled={snapshot.paused || !snapshot.connected}
                title="Get weather for your default city"
              >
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
                API Keys
              </button>

              <button
                type="button"
                className="quick-chip"
                onClick={onOpenMonitor}
                title="Open A-to-Z Activity Monitor"
              >
                Log
              </button>
            </div>

            <div className="input-shell">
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

              <textarea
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
                      : "Ask FLUX..."
                }
                disabled={snapshot.paused}
                aria-label="Message FLUX"
              />

              <button
                type="button"
                className="input-icon-btn input-icon-btn--send"
                onClick={submit}
                disabled={snapshot.paused || !input.trim()}
                title="Send (Enter)"
                aria-label="Send message"
              >
                <svg viewBox="0 0 18 18" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <path d="M3.5 9h10.8M9.8 4.5L14.5 9l-4.7 4.5" />
                </svg>
              </button>
            </div>
          </footer>
        </>
      )}
    </section>
  );
}
