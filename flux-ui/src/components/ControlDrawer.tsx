import type React from "react";
import { useEffect, useRef, useState } from "react";
import type { FluxSettings, FluxSnapshot } from "../shared/types";
import { SettingsSheet } from "./SettingsSheet";

interface ControlDrawerProps {
  snapshot: FluxSnapshot;
  composerRef: React.RefObject<HTMLTextAreaElement | null>;
  onSendChat: (text: string) => void;
  onAction: (action: "listen" | "weather" | "telegram" | "settings") => void;
  onTogglePause: () => void;
  onEmergencyStop: () => void;
  onToggleAuraPreview: () => void;
  onUpdateSettings: (patch: Partial<FluxSettings>) => void;
  onCollapse: () => void;
  onClearMessages: () => void;
  onTerminate: () => void;
}

const STATUS_LABELS: Record<FluxSnapshot["status"], string> = {
  connecting: "BOOTING",
  idle: "STANDBY",
  listening: "LISTENING",
  thinking: "THINKING",
  working: "ACTING",
  paused: "PAUSED",
  error: "ATTENTION",
  offline: "OFFLINE",
};

function formatTime(ts: number): string {
  return new Date(ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

export function ControlDrawer({
  snapshot,
  composerRef,
  onSendChat,
  onAction,
  onTogglePause,
  onEmergencyStop,
  onToggleAuraPreview,
  onUpdateSettings,
  onCollapse,
  onClearMessages,
  onTerminate,
}: ControlDrawerProps) {
  const [input, setInput] = useState("");
  const [showSettings, setShowSettings] = useState(false);
  const [confirmQuit, setConfirmQuit] = useState(false);
  const feedEndRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    feedEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [snapshot.messages.length]);

  useEffect(() => {
    if (!confirmQuit) return;
    const timer = window.setTimeout(() => setConfirmQuit(false), 3500);
    return () => window.clearTimeout(timer);
  }, [confirmQuit]);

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
      onCollapse();
    }
  };

  return (
    <main className={`control-drawer control-drawer--${snapshot.settings.dockEdge}`}>
      {/* Header */}
      <header className="drawer-header">
        <div className="brand-group">
          <span className="brand-wordmark">FLUX</span>
          <span className={`status-badge status-badge--${snapshot.status}`}>
            <span className="status-dot" />
            {STATUS_LABELS[snapshot.status]}
          </span>
        </div>

        <div className="header-actions">
          <button
            type="button"
            className={`icon-btn ${showSettings ? "is-active" : ""}`}
            onClick={() => setShowSettings((prev) => !prev)}
            title="HUD & Control Settings"
            aria-label="Toggle HUD settings"
            aria-pressed={showSettings}
          >
            <svg viewBox="0 0 20 20" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">
              <circle cx="10" cy="10" r="2.8" />
              <path d="M16.2 10a6.2 6.2 0 0 0-.1-1l1.6-1.2-1.5-2.6-1.9.7a6.4 6.4 0 0 0-1.7-1l-.3-2h-3l-.3 2a6.4 6.4 0 0 0-1.7 1l-1.9-.7-1.5 2.6L5.5 9a6.2 6.2 0 0 0 0 2l-1.6 1.2 1.5 2.6 1.9-.7a6.4 6.4 0 0 0 1.7 1l.3 2h3l.3-2a6.4 6.4 0 0 0 1.7-1l1.9.7 1.5-2.6-1.6-1.2c.1-.3.1-.7.1-1Z" />
            </svg>
          </button>

          <button
            type="button"
            className="icon-btn"
            onClick={onCollapse}
            title="Dock back to screen edge (Esc)"
            aria-label="Collapse panel to screen edge"
          >
            <svg viewBox="0 0 20 20" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round">
              <path d="M5 10h10" />
            </svg>
          </button>
        </div>
      </header>

      {/* Master Full-Control Strip */}
      <div className="control-strip" role="toolbar" aria-label="FLUX Master Controls">
        <button
          type="button"
          className={`ctrl-pill ${snapshot.paused ? "is-paused" : ""}`}
          onClick={onTogglePause}
        >
          {snapshot.paused ? "Resume" : "Pause"}
        </button>

        <button
          type="button"
          className={`ctrl-pill ${snapshot.auraPreview ? "is-amber" : ""}`}
          onClick={onToggleAuraPreview}
          title="Toggle live screen aura border (Phase 2 Vision HUD ready)"
        >
          {snapshot.auraPreview ? "Aura ON" : "Screen Aura"}
        </button>

        <button
          type="button"
          className="ctrl-pill ctrl-pill--stop"
          onClick={onEmergencyStop}
          title="Halt active task & pause (Ctrl+Shift+X)"
        >
          Stop
        </button>

        <button
          type="button"
          className={`ctrl-pill ctrl-pill--quit ${confirmQuit ? "is-confirm" : ""}`}
          onClick={() => {
            if (confirmQuit) onTerminate();
            else setConfirmQuit(true);
          }}
          title="Click twice to terminate FLUX completely"
        >
          {confirmQuit ? "Confirm?" : "Quit"}
        </button>
      </div>

      {/* Inline Settings Sheet OR Activity Feed */}
      {showSettings ? (
        <SettingsSheet
          settings={snapshot.settings}
          onUpdate={onUpdateSettings}
          onOpenBackendSettings={() => onAction("settings")}
          onTerminate={onTerminate}
          onClose={() => setShowSettings(false)}
        />
      ) : (
        <>
          <div className="chat-feed" role="log" aria-live="polite" aria-label="FLUX conversation">
            {snapshot.messages.length === 0 ? (
              <div className="empty-state">
                <p className="empty-title">FLUX Command Core</p>
                <p className="empty-sub">
                  Docked cleanly at your screen edge. Type a command, say <strong>&ldquo;Hey Flux&rdquo;</strong>, or press <kbd>Ctrl+Space</kbd> anytime.
                </p>
              </div>
            ) : (
              snapshot.messages.map((msg) => (
                <article key={msg.id} className={`msg msg--${msg.role}`}>
                  <div className="msg-meta">
                    <span className="msg-author">
                      {msg.role === "user" ? "YOU" : msg.role === "flux" ? "FLUX" : "SYS"}
                    </span>
                    <time className="msg-time">{formatTime(msg.timestamp)}</time>
                  </div>
                  <p className="msg-body">{msg.text}</p>
                </article>
              ))
            )}
            <div ref={feedEndRef} />
          </div>

          {/* Quick Actions Bar */}
          <div className="quick-bar">
            <button
              type="button"
              className="chip-btn"
              onClick={() => onAction("listen")}
              disabled={snapshot.paused || !snapshot.connected}
            >
              Listen (6s)
            </button>
            <button
              type="button"
              className="chip-btn"
              onClick={() => onAction("weather")}
              disabled={snapshot.paused || !snapshot.connected}
            >
              Weather
            </button>
            <button
              type="button"
              className={`chip-btn ${snapshot.telegramConnected ? "is-emerald" : ""}`}
              onClick={() => onAction("telegram")}
              disabled={!snapshot.connected}
            >
              Telegram {snapshot.telegramConnected ? "ON" : "OFF"}
            </button>
            <button
              type="button"
              className="chip-btn chip-btn--ghost"
              onClick={onClearMessages}
              disabled={snapshot.messages.length === 0}
            >
              Clear
            </button>
          </div>

          {/* Composer */}
          <div className="composer">
            <textarea
              ref={composerRef}
              className="composer-input"
              rows={1}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              placeholder={snapshot.paused ? "FLUX is paused — click Resume..." : "Command FLUX in English or Hinglish..."}
              disabled={snapshot.paused}
              aria-label="Command FLUX"
            />
            <button
              type="button"
              className="send-btn"
              onClick={submit}
              disabled={snapshot.paused || !input.trim()}
              aria-label="Send command"
            >
              <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M3.5 10h12.5M11 4.8L16.2 10 11 15.2" />
              </svg>
            </button>
          </div>
        </>
      )}
    </main>
  );
}
