import { useEffect, useState } from "react";
import type { BackendConfig, KeysTestResult, VisionProvider } from "../shared/types";

interface ApiKeysViewProps {
  connected: boolean;
  onClose: () => void;
  onOpenAdvancedTelegram: () => void;
}

const NVIDIA_PRESETS: { id: string; short: string }[] = [
  { id: "meta/llama-4-maverick-17b-128e-instruct", short: "Llama 4 Maverick (Best)" },
  { id: "meta/llama-4-scout-17b-16e-instruct", short: "Llama 4 Scout (Fast)" },
  { id: "nvidia/nemotron-3.5-super-vl-120b-a12b", short: "Nemotron 3.5 VL" },
];

const GEMINI_PRESETS = ["gemini-3.8-flash", "gemini-3.5-flash-lite"];

export function ApiKeysView({ connected, onClose, onOpenAdvancedTelegram }: ApiKeysViewProps) {
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [showKeys, setShowKeys] = useState(false);
  const [statusMsg, setStatusMsg] = useState<{ text: string; tone: "ok" | "err" | "muted" } | null>(null);

  const [visionProvider, setVisionProvider] = useState<VisionProvider>("auto");
  const [nvidiaApiKey, setNvidiaApiKey] = useState("");
  const [nvidiaModel, setNvidiaModel] = useState("meta/llama-4-maverick-17b-128e-instruct");
  const [geminiApiKey, setGeminiApiKey] = useState("");
  const [geminiModel, setGeminiModel] = useState("gemini-3.8-flash");
  const [groqApiKey, setGroqApiKey] = useState("");
  const [groqModel, setGroqModel] = useState("llama-3.3-70b-versatile");
  const [defaultCity, setDefaultCity] = useState("Nagpur");
  const [mouseTakeoverGuard, setMouseTakeoverGuard] = useState(true);
  const [confirmSensitive, setConfirmSensitive] = useState(true);

  useEffect(() => {
    let alive = true;
    void window.fluxApi?.getBackendConfig().then((cfg: BackendConfig | null) => {
      if (!alive) return;
      if (cfg) {
        setVisionProvider(cfg.visionProvider || "auto");
        setNvidiaApiKey(cfg.nvidiaApiKey || "");
        setNvidiaModel(cfg.nvidiaModel || "meta/llama-4-maverick-17b-128e-instruct");
        setGeminiApiKey(cfg.geminiApiKey || "");
        setGeminiModel(cfg.geminiModel || "gemini-3.8-flash");
        setGroqApiKey(cfg.groqApiKey || "");
        setGroqModel(cfg.groqModel || "llama-3.3-70b-versatile");
        setDefaultCity(cfg.defaultCity || "Nagpur");
        setMouseTakeoverGuard(Boolean(cfg.mouseTakeoverGuard));
        setConfirmSensitive(Boolean(cfg.confirmSensitive));
      }
      setLoading(false);
    });
    return () => {
      alive = false;
    };
  }, []);

  const currentPayload = () => ({
    visionProvider,
    nvidiaApiKey: nvidiaApiKey.trim(),
    nvidiaModel: nvidiaModel.trim() || "meta/llama-4-maverick-17b-128e-instruct",
    geminiApiKey: geminiApiKey.trim(),
    geminiModel: geminiModel.trim() || "gemini-3.8-flash",
    groqApiKey: groqApiKey.trim(),
    groqModel: groqModel.trim() || "llama-3.3-70b-versatile",
    defaultCity: defaultCity.trim() || "Nagpur",
    mouseTakeoverGuard,
    confirmSensitive,
  });

  const handleSave = async () => {
    setSaving(true);
    setStatusMsg(null);
    const res = await window.fluxApi.saveBackendConfig(currentPayload());
    setSaving(false);
    setStatusMsg({
      text: res.message || (res.ok ? "Saved and activated!" : "Could not save keys."),
      tone: res.ok ? "ok" : "err",
    });
  };

  const handleTest = async () => {
    setTesting(true);
    setStatusMsg({ text: "Saving & testing providers...", tone: "muted" });
    await window.fluxApi.saveBackendConfig(currentPayload());
    const res: KeysTestResult = await window.fluxApi.testBackendKeys();
    setTesting(false);
    setStatusMsg({
      text: res.detail || (res.ok ? "Keys verified!" : "Key check failed."),
      tone: res.ok ? "ok" : "err",
    });
  };

  return (
    <div className="keys-view" aria-label="API Keys Setup">
      <div className="keys-top">
        <span className="keys-title">API Keys &amp; Providers</span>
        <div className="keys-top-actions">
          <button
            type="button"
            className="keys-link-btn"
            onClick={() => setShowKeys((prev) => !prev)}
          >
            {showKeys ? "Hide" : "Show"}
          </button>
          <button type="button" className="keys-link-btn is-amber" onClick={onClose}>
            Done
          </button>
        </div>
      </div>

      {loading ? (
        <div className="keys-loading">Loading config...</div>
      ) : (
        <div className="keys-scroll">
          {/* Vision Priority Selector */}
          <div className="keys-field">
            <span className="keys-label-row">
              <span>Vision Priority (Auto-Failover)</span>
            </span>
            <div className="keys-seg" role="group" aria-label="Vision provider priority">
              {(["auto", "nvidia", "gemini"] as VisionProvider[]).map((opt) => (
                <button
                  key={opt}
                  type="button"
                  className={`keys-seg-btn ${visionProvider === opt ? "is-active" : ""}`}
                  onClick={() => setVisionProvider(opt)}
                >
                  {opt === "auto" ? "Auto" : opt === "nvidia" ? "NVIDIA First" : "Gemini First"}
                </button>
              ))}
            </div>
          </div>

          {/* NVIDIA NIM */}
          <label className="keys-field">
            <span className="keys-label-row">
              <span>NVIDIA NIM API Key</span>
              <span className={`keys-badge ${nvidiaApiKey.trim() ? "is-ok" : ""}`}>
                {nvidiaApiKey.trim() ? "SET" : "MISSING"}
              </span>
            </span>
            <input
              type={showKeys ? "text" : "password"}
              className="keys-input"
              value={nvidiaApiKey}
              onChange={(e) => setNvidiaApiKey(e.target.value)}
              placeholder="Paste nvapi-... key from build.nvidia.com"
              autoComplete="off"
              spellCheck={false}
            />
          </label>

          <div className="keys-field">
            <span className="keys-label-row">
              <span>NVIDIA Vision Model</span>
            </span>
            <input
              type="text"
              className="keys-input"
              value={nvidiaModel}
              onChange={(e) => setNvidiaModel(e.target.value)}
              placeholder="meta/llama-4-maverick-17b-128e-instruct"
              spellCheck={false}
            />
            <div className="keys-preset-row">
              {NVIDIA_PRESETS.map((preset) => (
                <button
                  key={preset.id}
                  type="button"
                  className={`keys-preset ${nvidiaModel === preset.id ? "is-active" : ""}`}
                  onClick={() => setNvidiaModel(preset.id)}
                  title={preset.id}
                >
                  {preset.short}
                </button>
              ))}
            </div>
          </div>

          {/* Gemini */}
          <label className="keys-field">
            <span className="keys-label-row">
              <span>Gemini API Key</span>
              <span className={`keys-badge ${geminiApiKey.trim() ? "is-ok" : ""}`}>
                {geminiApiKey.trim() ? "SET" : "MISSING"}
              </span>
            </span>
            <input
              type={showKeys ? "text" : "password"}
              className="keys-input"
              value={geminiApiKey}
              onChange={(e) => setGeminiApiKey(e.target.value)}
              placeholder="Paste AIza... key here"
              autoComplete="off"
              spellCheck={false}
            />
          </label>

          <div className="keys-field">
            <span className="keys-label-row">
              <span>Gemini Model</span>
            </span>
            <input
              type="text"
              className="keys-input"
              value={geminiModel}
              onChange={(e) => setGeminiModel(e.target.value)}
              placeholder="gemini-3.8-flash"
              spellCheck={false}
            />
            <div className="keys-preset-row">
              {GEMINI_PRESETS.map((preset) => (
                <button
                  key={preset}
                  type="button"
                  className={`keys-preset ${geminiModel === preset ? "is-active" : ""}`}
                  onClick={() => setGeminiModel(preset)}
                >
                  {preset}
                </button>
              ))}
            </div>
          </div>

          {/* Groq */}
          <label className="keys-field">
            <span className="keys-label-row">
              <span>Groq API Key (Fast Chat)</span>
              <span className={`keys-badge ${groqApiKey.trim() ? "is-ok" : ""}`}>
                {groqApiKey.trim() ? "SET" : "OPTIONAL"}
              </span>
            </span>
            <input
              type={showKeys ? "text" : "password"}
              className="keys-input"
              value={groqApiKey}
              onChange={(e) => setGroqApiKey(e.target.value)}
              placeholder="Paste gsk_... key here"
              autoComplete="off"
              spellCheck={false}
            />
          </label>

          <label className="keys-field">
            <span className="keys-label-row">
              <span>Groq Model</span>
            </span>
            <input
              type="text"
              className="keys-input"
              value={groqModel}
              onChange={(e) => setGroqModel(e.target.value)}
              placeholder="llama-3.3-70b-versatile"
              spellCheck={false}
            />
          </label>

          <label className="keys-field">
            <span className="keys-label-row">
              <span>Weather City</span>
            </span>
            <input
              type="text"
              className="keys-input"
              value={defaultCity}
              onChange={(e) => setDefaultCity(e.target.value)}
              placeholder="Nagpur"
            />
          </label>

          <div className="keys-checks">
            <label className="keys-check-row">
              <input
                type="checkbox"
                checked={mouseTakeoverGuard}
                onChange={(e) => setMouseTakeoverGuard(e.target.checked)}
              />
              <span>Stop FLUX if I move mouse</span>
            </label>
            <label className="keys-check-row">
              <input
                type="checkbox"
                checked={confirmSensitive}
                onChange={(e) => setConfirmSensitive(e.target.checked)}
              />
              <span>Confirm before Send / Delete</span>
            </label>
          </div>

          {statusMsg && (
            <div className={`keys-status keys-status--${statusMsg.tone}`}>
              {statusMsg.text}
            </div>
          )}

          <div className="keys-btn-row">
            <button
              type="button"
              className="keys-btn keys-btn--primary"
              disabled={!connected || saving || testing}
              onClick={() => void handleSave()}
            >
              {saving ? "Saving..." : "Save & Activate"}
            </button>
            <button
              type="button"
              className="keys-btn"
              disabled={!connected || saving || testing}
              onClick={() => void handleTest()}
            >
              {testing ? "Testing..." : "Test Keys"}
            </button>
          </div>

          <button
            type="button"
            className="keys-advanced-btn"
            disabled={!connected}
            onClick={onOpenAdvancedTelegram}
          >
            Open Telegram / Advanced Dialog...
          </button>
        </div>
      )}
    </div>
  );
}
