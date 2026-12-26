import { useEffect, useId, useState } from "react";
import type {
  AuraTheme,
  BackendConfig,
  FluxSettings,
  FluxSnapshot,
} from "../shared/types";

interface WelcomeWizardProps {
  snapshot: FluxSnapshot;
  onUpdateSettings: (patch: Partial<FluxSettings>) => void;
  onComplete: () => void;
}

const STEPS = [
  { id: 0, label: "Welcome" },
  { id: 1, label: "AI Keys" },
  { id: 2, label: "Style" },
  { id: 3, label: "Launch" },
] as const;

const THEME_OPTIONS: { id: AuraTheme; label: string; desc: string; swatch: string }[] = [
  { id: "amber", label: "Amber Ember", desc: "Signature molten core", swatch: "linear-gradient(135deg, #FFB020, #FF6B2B)" },
  { id: "electric", label: "Electric Blue", desc: "Crisp cobalt arc", swatch: "linear-gradient(135deg, #38BDF8, #2563EB)" },
  { id: "neon", label: "Neon Cyber", desc: "Cyan-magenta pulse", swatch: "linear-gradient(135deg, #FF2E93, #00F5D4)" },
  { id: "aurora", label: "Aurora", desc: "Northern spectral sheen", swatch: "linear-gradient(135deg, #10B981, #06B6D4, #A855F7)" },
  { id: "prism", label: "Prism", desc: "Full chromatic spectrum", swatch: "conic-gradient(#FFB020, #FF2E93, #8B5CF6, #38BDF8, #10B981, #FFB020)" },
  { id: "crimson", label: "Crimson Pulse", desc: "High-contrast obsidian", swatch: "linear-gradient(135deg, #FF4D4D, #EC4899)" },
];

export function WelcomeWizard({ snapshot, onUpdateSettings, onComplete }: WelcomeWizardProps) {
  const [step, setStep] = useState(0);
  const [loadingKeys, setLoadingKeys] = useState(true);
  const [savingKeys, setSavingKeys] = useState(false);
  const [showSecrets, setShowSecrets] = useState(false);
  const [geminiKey, setGeminiKey] = useState("");
  const [groqKey, setGroqKey] = useState("");
  const [nvidiaKey, setNvidiaKey] = useState("");
  const [configured, setConfigured] = useState({ gemini: false, groq: false, nvidia: false });
  const [keyStatus, setKeyStatus] = useState<{ tone: "ok" | "err" | "muted"; text: string } | null>(null);

  const geminiId = useId();
  const groqId = useId();
  const nvidiaId = useId();

  useEffect(() => {
    let active = true;
    void window.fluxApi?.getBackendConfig().then((cfg: BackendConfig | null) => {
      if (!active) return;
      if (cfg) {
        setGeminiKey(cfg.geminiApiKey || "");
        setGroqKey(cfg.groqApiKey || "");
        setNvidiaKey(cfg.nvidiaApiKey || "");
        setConfigured({
          gemini: Boolean(cfg.geminiConfigured),
          groq: Boolean(cfg.groqConfigured),
          nvidia: Boolean(cfg.nvidiaConfigured),
        });
      }
      setLoadingKeys(false);
    });
    return () => {
      active = false;
    };
  }, [snapshot.connected]);

  const handleSaveAndVerifyKeys = async () => {
    if (!snapshot.connected || savingKeys) return;
    setSavingKeys(true);
    setKeyStatus({ tone: "muted", text: "Saving & verifying keys..." });
    try {
      const saveRes = await window.fluxApi.saveBackendConfig({
        geminiApiKey: geminiKey.trim(),
        groqApiKey: groqKey.trim(),
        nvidiaApiKey: nvidiaKey.trim(),
      });
      if (!saveRes.ok) {
        setKeyStatus({ tone: "err", text: saveRes.message });
        setSavingKeys(false);
        return;
      }
      setConfigured({
        gemini: Boolean(geminiKey.trim()),
        groq: Boolean(groqKey.trim()),
        nvidia: Boolean(nvidiaKey.trim()),
      });
      const testRes = await window.fluxApi.testBackendKeys();
      setKeyStatus({
        tone: testRes.ok ? "ok" : "err",
        text: testRes.detail || (testRes.ok ? "Keys saved and verified!" : "Verification returned warnings."),
      });
    } catch {
      setKeyStatus({ tone: "err", text: "Could not reach backend to save keys." });
    } finally {
      setSavingKeys(false);
    }
  };

  return (
    <div className="welcome-shell" data-theme={snapshot.settings.auraTheme}>
      <div className="welcome-ambient" aria-hidden="true" />
      <div className="welcome-top-rim" aria-hidden="true" />

      <header className="welcome-titlebar">
        <div className="welcome-brand-mini">
          <span className="brand-emblem" aria-hidden="true">
            <svg viewBox="0 0 18 18" width="13" height="13">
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
          <span className="welcome-kicker">FLUX SETUP · v{snapshot.updateState.currentVersion}</span>
        </div>

        <nav className="welcome-steps" aria-label="Onboarding steps">
          {STEPS.map((item, idx) => {
            const isCurrent = step === idx;
            const isDone = step > idx;
            return (
              <button
                key={item.id}
                type="button"
                className={`welcome-step-pill ${isCurrent ? "is-current" : ""} ${isDone ? "is-done" : ""}`}
                aria-current={isCurrent ? "step" : undefined}
                onClick={() => setStep(idx)}
              >
                <span className="welcome-step-num">{isDone ? "✓" : idx + 1}</span>
                <span className="welcome-step-label">{item.label}</span>
              </button>
            );
          })}
        </nav>

        <button
          type="button"
          className="welcome-close-btn"
          title="Close setup"
          aria-label="Close setup wizard"
          onClick={onComplete}
        >
          <svg viewBox="0 0 18 18" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" aria-hidden="true">
            <path d="M4.5 4.5l9 9M13.5 4.5l-9 9" />
          </svg>
        </button>
      </header>

      <main className="welcome-body">
        {step === 0 && (
          <section className="welcome-stage" aria-labelledby="welcome-heading">
            <div className="welcome-hero">
              <div className="welcome-logo-frame">
                <div className="welcome-logo-glow" aria-hidden="true" />
                <img
                  src="./flux-logo.jpg"
                  alt="FLUX AI Assistant Logo"
                  className="welcome-logo-img"
                />
              </div>
              <div className="welcome-hero-copy">
                <h1 id="welcome-heading" className="welcome-title">
                  Meet <span>FLUX</span>
                </h1>
                <p className="welcome-subtitle">
                  Your real-time Voice &amp; Vision Windows co-pilot. Talk naturally, inspect what&apos;s on screen, and automate desktop workflows safely.
                </p>
              </div>
            </div>

            <div className="welcome-feature-grid">
              <article className="welcome-card">
                <div className="welcome-card-icon" aria-hidden="true">
                  <svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M2.5 10s3-5.2 7.5-5.2S17.5 10 17.5 10s-3 5.2-7.5 5.2S2.5 10 2.5 10Z" />
                    <circle cx="10" cy="10" r="2.3" />
                  </svg>
                </div>
                <h2>Live Screen Vision</h2>
                <p>Understands your active window, reads real UI controls, and verifies slider &amp; button changes.</p>
              </article>

              <article className="welcome-card">
                <div className="welcome-card-icon" aria-hidden="true">
                  <svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
                    <rect x="7.5" y="2.5" width="5" height="9" rx="2.5" />
                    <path d="M4.8 9.8a5.2 5.2 0 0 0 10.4 0M10 15v2.5M7.5 17.5h5" />
                  </svg>
                </div>
                <h2>English · Hindi · Hinglish</h2>
                <p>Speak naturally in Live Mode or trigger 6-second voice commands without switching apps.</p>
              </article>

              <article className="welcome-card">
                <div className="welcome-card-icon" aria-hidden="true">
                  <svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M10 2.5 16 5v4.8c0 3.7-2.6 6.8-6 7.7-3.4-.9-6-4-6-7.7V5l6-2.5Z" />
                    <path d="m7.6 10.2 1.7 1.7 3.3-3.5" />
                  </svg>
                </div>
                <h2>Built-In Safety Guards</h2>
                <p>Asks before closing, deleting, resetting, or submitting—plus instant Ctrl+Shift+X emergency stop.</p>
              </article>
            </div>
          </section>
        )}

        {step === 1 && (
          <section className="welcome-stage" aria-labelledby="keys-heading">
            <div className="welcome-section-head">
              <div>
                <h1 id="keys-heading" className="welcome-heading">Connect AI Providers</h1>
                <p className="welcome-desc">
                  Add your API keys so FLUX can power Live Vision, Whisper voice, and desktop reasoning. Stored locally on your device.
                </p>
              </div>
              <button
                type="button"
                className="welcome-ghost-btn"
                onClick={() => setShowSecrets((s) => !s)}
              >
                {showSecrets ? "Hide Keys" : "Show Keys"}
              </button>
            </div>

            {loadingKeys ? (
              <div className="welcome-loading">Syncing backend configuration...</div>
            ) : (
              <div className="welcome-keys-list">
                <div className="welcome-field">
                  <div className="welcome-field-top">
                    <label htmlFor={geminiId}>Gemini API Key (Recommended — Live Mode &amp; Vision)</label>
                    <span className={`welcome-badge ${configured.gemini || geminiKey.trim() ? "is-ok" : ""}`}>
                      {configured.gemini || geminiKey.trim() ? "Configured" : "Not set"}
                    </span>
                  </div>
                  <input
                    id={geminiId}
                    type={showSecrets ? "text" : "password"}
                    className="welcome-input"
                    value={geminiKey}
                    onChange={(e) => setGeminiKey(e.target.value)}
                    placeholder="AIza..."
                    autoComplete="off"
                  />
                </div>

                <div className="welcome-field">
                  <div className="welcome-field-top">
                    <label htmlFor={groqId}>Groq API Key (Fast Whisper Speech &amp; Chat)</label>
                    <span className={`welcome-badge ${configured.groq || groqKey.trim() ? "is-ok" : ""}`}>
                      {configured.groq || groqKey.trim() ? "Configured" : "Not set"}
                    </span>
                  </div>
                  <input
                    id={groqId}
                    type={showSecrets ? "text" : "password"}
                    className="welcome-input"
                    value={groqKey}
                    onChange={(e) => setGroqKey(e.target.value)}
                    placeholder="gsk_..."
                    autoComplete="off"
                  />
                </div>

                <div className="welcome-field">
                  <div className="welcome-field-top">
                    <label htmlFor={nvidiaId}>NVIDIA NIM API Key (Optional Vision Fallback)</label>
                    <span className={`welcome-badge ${configured.nvidia || nvidiaKey.trim() ? "is-ok" : ""}`}>
                      {configured.nvidia || nvidiaKey.trim() ? "Configured" : "Optional"}
                    </span>
                  </div>
                  <input
                    id={nvidiaId}
                    type={showSecrets ? "text" : "password"}
                    className="welcome-input"
                    value={nvidiaKey}
                    onChange={(e) => setNvidiaKey(e.target.value)}
                    placeholder="nvapi-..."
                    autoComplete="off"
                  />
                </div>

                <div className="welcome-verify-row">
                  <button
                    type="button"
                    className="welcome-secondary-btn"
                    disabled={!snapshot.connected || savingKeys}
                    onClick={() => void handleSaveAndVerifyKeys()}
                  >
                    {savingKeys ? "Verifying..." : "Save & Verify Keys"}
                  </button>
                  {keyStatus ? (
                    <span className={`welcome-verify-msg is-${keyStatus.tone}`}>{keyStatus.text}</span>
                  ) : (
                    <span className="welcome-verify-msg is-muted">
                      {snapshot.connected ? "You can also configure keys later from Settings." : "Waiting for FLUX Python core..."}
                    </span>
                  )}
                </div>
              </div>
            )}
          </section>
        )}

        {step === 2 && (
          <section className="welcome-stage" aria-labelledby="style-heading">
            <div className="welcome-section-head">
              <div>
                <h1 id="style-heading" className="welcome-heading">Personalize HUD &amp; Voice</h1>
                <p className="welcome-desc">
                  Choose your glow signature and feedback preferences. Changes apply live right now.
                </p>
              </div>
            </div>

            <div className="welcome-theme-grid" role="group" aria-label="Select HUD theme">
              {THEME_OPTIONS.map((t) => {
                const selected = snapshot.settings.auraTheme === t.id;
                return (
                  <button
                    key={t.id}
                    type="button"
                    className={`welcome-theme-card ${selected ? "is-selected" : ""}`}
                    aria-pressed={selected}
                    onClick={() => onUpdateSettings({ auraTheme: t.id })}
                  >
                    <span className="welcome-theme-swatch" style={{ background: t.swatch }} aria-hidden="true" />
                    <span className="welcome-theme-info">
                      <strong>{t.label}</strong>
                      <small>{t.desc}</small>
                    </span>
                  </button>
                );
              })}
            </div>

            <div className="welcome-toggles">
              <button
                type="button"
                className="welcome-toggle-row"
                aria-pressed={snapshot.settings.screenAuraEnabled}
                onClick={() => onUpdateSettings({ screenAuraEnabled: !snapshot.settings.screenAuraEnabled })}
              >
                <span>
                  <strong>Screen Aura</strong>
                  <small>Luminous perimeter &amp; voice glow while FLUX is active</small>
                </span>
                <span className={`menu-pill ${snapshot.settings.screenAuraEnabled ? "is-on" : ""}`}>
                  {snapshot.settings.screenAuraEnabled ? "ON" : "OFF"}
                </span>
              </button>

              <button
                type="button"
                className="welcome-toggle-row"
                aria-pressed={snapshot.settings.voiceReplies}
                onClick={() => onUpdateSettings({ voiceReplies: !snapshot.settings.voiceReplies })}
              >
                <span>
                  <strong>Spoken Replies</strong>
                  <small>Speak replies aloud after text commands</small>
                </span>
                <span className={`menu-pill ${snapshot.settings.voiceReplies ? "is-on" : ""}`}>
                  {snapshot.settings.voiceReplies ? "ON" : "OFF"}
                </span>
              </button>

              <button
                type="button"
                className="welcome-toggle-row"
                aria-pressed={snapshot.settings.soundCues}
                onClick={() => onUpdateSettings({ soundCues: !snapshot.settings.soundCues })}
              >
                <span>
                  <strong>Sound Cues</strong>
                  <small>Subtle chimes when opening HUD or stopping tasks</small>
                </span>
                <span className={`menu-pill ${snapshot.settings.soundCues ? "is-on" : ""}`}>
                  {snapshot.settings.soundCues ? "ON" : "OFF"}
                </span>
              </button>
            </div>
          </section>
        )}

        {step === 3 && (
          <section className="welcome-stage" aria-labelledby="ready-heading">
            <div className="welcome-ready-top">
              <img src="./flux-logo.jpg" alt="" className="welcome-mini-logo" aria-hidden="true" />
              <div>
                <h1 id="ready-heading" className="welcome-heading">You&apos;re All Set</h1>
                <p className="welcome-desc">
                  FLUX runs quietly in your system tray and floating HUD dock. Here are your quick controls:
                </p>
              </div>
            </div>

            <div className="welcome-shortcuts-grid">
              <div className="welcome-shortcut-card">
                <kbd>Ctrl + Space</kbd>
                <strong>Toggle Chat HUD</strong>
                <span>Open or collapse the command panel anytime</span>
              </div>
              <div className="welcome-shortcut-card">
                <kbd>Ctrl + Shift + X</kbd>
                <strong>Emergency Stop</strong>
                <span>Instantly pause automation and abort speech</span>
              </div>
              <div className="welcome-shortcut-card">
                <kbd>Hover HUD Bar</kbd>
                <strong>Quick Controls</strong>
                <span>Reveal Chat, Mute, &amp; Settings — drag bar anywhere</span>
              </div>
              <div className="welcome-shortcut-card">
                <kbd>&ldquo;Hey Flux&rdquo;</kbd>
                <strong>Voice Trigger</strong>
                <span>Start hands-free or launch Live Mode for real-time talk</span>
              </div>
            </div>

            <div className="welcome-ready-status">
              <span className={`status-chip status-chip--${snapshot.connected ? "idle" : "paused"}`}>
                <span className="status-chip-dot" />
                {snapshot.connected ? "FLUX Core Online" : "Connecting to Core..."}
              </span>
              <span className="welcome-ready-note">
                You can reopen this guide anytime from Settings → Welcome Guide.
              </span>
            </div>
          </section>
        )}
      </main>

      <footer className="welcome-footer">
        <div className="welcome-footer-left">
          {step === 0 ? (
            <button type="button" className="welcome-ghost-btn" onClick={onComplete}>
              Skip Setup
            </button>
          ) : (
            <button type="button" className="welcome-ghost-btn" onClick={() => setStep((s) => Math.max(0, s - 1))}>
              ← Back
            </button>
          )}
        </div>

        <div className="welcome-dots" aria-hidden="true">
          {STEPS.map((s) => (
            <span key={s.id} className={`welcome-dot ${step === s.id ? "is-active" : ""}`} />
          ))}
        </div>

        <div className="welcome-footer-right">
          {step < STEPS.length - 1 ? (
            <button
              type="button"
              className="welcome-primary-btn"
              onClick={() => setStep((s) => Math.min(STEPS.length - 1, s + 1))}
            >
              {step === 0 ? "Get Started →" : "Continue →"}
            </button>
          ) : (
            <button type="button" className="welcome-primary-btn" onClick={onComplete}>
              Launch FLUX
            </button>
          )}
        </div>
      </footer>
    </div>
  );
}
