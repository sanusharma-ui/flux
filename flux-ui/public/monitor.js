import { HISTORY_LIMIT, isError, summarize, summaryText } from "./diagnostics.js";
(() => {
  "use strict";

  const MAX_ENTRIES = HISTORY_LIMIT;
  const search = document.getElementById("traceSearch");
  const CATEGORIES = ["VOICE", "AI", "LIVE", "OS", "IPC", "ERROR"];

  /** @type {Array<{category:string,level:string,stage:string,detail:string,meta?:Record<string,unknown>,ts:number}>} */
  let entries = [];
  let activeFilter = "ALL";
  let autoScrollPaused = false;
  let lastSnapshot = null;
  let isExportingPdf = false;
  let pdfFeedbackTimer = null;

  const state = {
    connected: false,
    status: "connecting",
    providersText: "Providers: awaiting backend sync...",
    voiceStage: "IDLE",
    peak: null,
    rms: null,
    isSilence: null,
    lastTranscript: "—",
    liveState: "OFF",
    liveMuted: false,
    liveVideo: 0,
    liveMic: 0,
    liveSpeaker: 0,
    liveModel: "—",
    lastAiModel: "—",
    lastAiLatencyMs: null,
    lastOsAction: "—",
  };

  // DOM Elements
  const el = {
    brandDot: document.getElementById("brandDot"),
    eventCountPill: document.getElementById("eventCountPill"),
    errorCountPill: document.getElementById("errorCountPill"),

    backendConnBadge: document.getElementById("backendConnBadge"),
    backendStateVal: document.getElementById("backendStateVal"),
    backendModelsVal: document.getElementById("backendModelsVal"),

    voiceStageBadge: document.getElementById("voiceStageBadge"),
    micMeterTrack: document.getElementById("micMeterTrack"),
    micMeterFill: document.getElementById("micMeterFill"),
    micLevelText: document.getElementById("micLevelText"),
    micSignalTag: document.getElementById("micSignalTag"),
    voiceTranscriptVal: document.getElementById("voiceTranscriptVal"),

    liveStateBadge: document.getElementById("liveStateBadge"),
    liveMutedBadge: document.getElementById("liveMutedBadge"),
    liveVideoCount: document.getElementById("liveVideoCount"),
    liveMicCount: document.getElementById("liveMicCount"),
    liveSpeakerCount: document.getElementById("liveSpeakerCount"),
    liveModelVal: document.getElementById("liveModelVal"),

    aiLatencyVal: document.getElementById("aiLatencyVal"),
    aiModelVal: document.getElementById("aiModelVal"),
    osActionVal: document.getElementById("osActionVal"),

    filterGroup: document.getElementById("filterGroup"),
    btnAutoScroll: document.getElementById("btnAutoScroll"),
    btnCopyLog: document.getElementById("btnCopyLog"),
    btnDownloadPdf: document.getElementById("btnDownloadPdf"),
    btnClearLog: document.getElementById("btnClearLog"),
    pdfExportStatus: document.getElementById("pdfExportStatus"),

    feedWrap: document.querySelector(".feed-wrap"),
    feedList: document.getElementById("feedList"),
    feedEmpty: document.getElementById("feedEmpty"),
  };

  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function pad3(n) {
    return String(n).padStart(3, "0");
  }

  function formatTimestamp(ts) {
    const d = new Date(typeof ts === "number" && Number.isFinite(ts) ? ts : Date.now());
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}.${pad3(d.getMilliseconds())}`;
  }

  function normalizeAudioLevel(val) {
    if (typeof val !== "number" || !Number.isFinite(val) || val <= 0) return 0;
    if (val > 1.0) {
      return Math.min(1, val > 100 ? val / 32768 : val / 100);
    }
    return Math.min(1, val);
  }

  function formatLevelNum(val) {
    if (typeof val !== "number" || !Number.isFinite(val)) return "—";
    if (val > 10) return String(Math.round(val));
    return val.toFixed(3);
  }

  function pickNumber(obj, keys) {
    if (!obj || typeof obj !== "object") return null;
    for (const k of keys) {
      const v = obj[k];
      if (typeof v === "number" && Number.isFinite(v)) return v;
    }
    return null;
  }

  function pickString(obj, keys) {
    if (!obj || typeof obj !== "object") return null;
    for (const k of keys) {
      const v = obj[k];
      if (typeof v === "string" && v.trim()) return v.trim();
    }
    return null;
  }

  function safeMetaString(meta) {
    if (!meta || typeof meta !== "object") return "";
    const keys = Object.keys(meta);
    if (keys.length === 0) return "";
    try {
      return JSON.stringify(meta);
    } catch {
      return "";
    }
  }

  function applySnapshot(snap) {
    if (!snap || typeof snap !== "object") return;
    lastSnapshot = snap;
    state.connected = Boolean(snap.connected);
    if (typeof snap.status === "string") {
      state.status = snap.status;
    }
    if (snap.liveActive) {
      state.liveState = "ACTIVE";
      state.liveMuted = Boolean(snap.liveMuted);
      if (state.voiceStage !== "ERROR") {
        state.voiceStage = state.liveMuted ? "MUTED" : "LIVE MIC";
      }
    } else {
      if (state.liveState === "ACTIVE") {
        state.liveState = "OFF";
      }
      state.liveMuted = false;
      if (snap.status === "listening") {
        state.voiceStage = "RECORDING";
      } else if (state.voiceStage === "LIVE MIC" || state.voiceStage === "MUTED") {
        state.voiceStage = "IDLE";
      }
    }
    renderStatusCards();
  }

  function ingestTraceIntoState(trace) {
    if (!trace || typeof trace !== "object") return;
    const cat = String(trace.category || "IPC").toUpperCase();
    const level = String(trace.level || "info").toLowerCase();
    const stage = String(trace.stage || "").toLowerCase();
    const detail = String(trace.detail || "");
    const meta = trace.meta && typeof trace.meta === "object" ? trace.meta : null;

    // Backend connection & provider/model summary
    if (stage === "backend_ready") {
      state.connected = true;
      if (state.status === "connecting" || state.status === "offline") {
        state.status = "idle";
      }
    } else if (stage === "backend_disconnect") {
      state.connected = false;
      state.status = "offline";
      state.liveState = "OFF";
      state.liveMuted = false;
    }

    if (stage === "config_sync" || stage === "reload" || stage === "startup" || stage === "config_reload") {
      if (meta) {
        const parts = [];
        const visionProv = pickString(meta, ["visionProvider", "vision_provider"]);
        const geminiModel = pickString(meta, ["geminiModel", "gemini_model"]);
        const groqModel = pickString(meta, ["groqModel", "groq_model"]);
        const nvidiaModel = pickString(meta, ["nvidiaModel", "nvidia_model"]);
        const whisperModel = pickString(meta, ["whisperModel", "whisper_model"]);
        const liveModel = pickString(meta, ["geminiLiveModel", "gemini_live_model", "live_model"]);

        if (visionProv) parts.push(`vision:${visionProv}`);
        if (geminiModel) parts.push(geminiModel);
        if (groqModel) parts.push(groqModel);
        if (nvidiaModel && (!visionProv || visionProv === "nvidia" || visionProv === "auto")) {
          parts.push(nvidiaModel);
        }
        if (whisperModel) parts.push(`stt:${whisperModel}`);
        if (liveModel) state.liveModel = liveModel;

        if (parts.length > 0) {
          state.providersText = parts.join(" · ");
        } else if (detail) {
          state.providersText = detail;
        }
      } else if (detail) {
        state.providersText = detail;
      }
    }

    // Audio peak / rms meter (from VOICE or LIVE traces)
    if (meta) {
      const peakVal = pickNumber(meta, ["peak", "peak_level", "max_level"]);
      const rmsVal = pickNumber(meta, ["rms", "rms_level", "audio_rms"]);
      if (peakVal !== null || rmsVal !== null) {
        if (peakVal !== null) state.peak = peakVal;
        if (rmsVal !== null) state.rms = rmsVal;
        if (typeof meta.is_silence === "boolean") {
          state.isSilence = meta.is_silence;
        } else if (typeof meta.silence === "boolean") {
          state.isSilence = meta.silence;
        } else {
          const checkNorm = normalizeAudioLevel(peakVal !== null ? peakVal : rmsVal);
          state.isSilence = checkNorm < 0.008;
        }
      }
    }

    // Voice / Mic state
    if (cat === "VOICE") {
      if (level === "error" || stage.includes("error") || stage.includes("fail")) {
        state.voiceStage = "ERROR";
      } else if (stage.includes("transcrib") || stage.includes("whisper") || stage.includes("stt")) {
        if (level === "ok" || stage === "transcribed" || stage.includes("done") || stage.includes("result")) {
          state.voiceStage = "IDLE";
        } else {
          state.voiceStage = "TRANSCRIBING";
        }
      } else if (stage.includes("record_done") || stage.includes("recorded") || stage.includes("audio_captured")) {
        state.voiceStage = state.isSilence ? "IDLE" : "TRANSCRIBING";
      } else if (stage.includes("record") || stage.includes("mic") || stage.includes("listen")) {
        state.voiceStage = "RECORDING";
      } else if (stage.includes("done") || stage.includes("idle") || stage.includes("empty") || stage === "silence") {
        state.voiceStage = "IDLE";
      }

      const tx = pickString(meta, ["transcript", "text"]);
      if (tx) {
        state.lastTranscript = tx;
      } else if (
        (stage.includes("transcrib") || stage.includes("transcript") || stage.includes("result")) &&
        detail &&
        level !== "error"
      ) {
        const quoted = detail.match(/["“](.+?)["”]/);
        if (quoted && quoted[1]) {
          state.lastTranscript = quoted[1];
        } else if (detail.toLowerCase().includes("silence") || detail.toLowerCase().includes("empty")) {
          state.lastTranscript = "(empty / silence)";
        }
      }
    }

    // Live Mode state & counters
    if (cat === "LIVE") {
      const liveModel = pickString(meta, ["model", "geminiLiveModel", "gemini_live_model"]);
      if (liveModel) state.liveModel = liveModel;

      if (stage === "connecting" || stage === "live_connecting") {
        state.liveState = "CONNECTING";
        state.liveVideo = 0;
        state.liveMic = 0;
        state.liveSpeaker = 0;
        if (!liveModel) {
          const m = detail.match(/gemini-[a-zA-Z0-9._-]+/);
          if (m) state.liveModel = m[0];
        }
      } else if (stage === "connected" || stage === "live_connected") {
        state.liveState = "ACTIVE";
        if (!state.liveMuted) state.voiceStage = "LIVE MIC";
      } else if (stage === "disconnected" || stage === "stopped" || stage === "closed") {
        state.liveState = "OFF";
        state.liveMuted = false;
        if (state.voiceStage === "LIVE MIC" || state.voiceStage === "MUTED") {
          state.voiceStage = "IDLE";
        }
      } else if (stage === "muted") {
        state.liveMuted = true;
        if (state.liveState !== "OFF") state.voiceStage = "MUTED";
      } else if (stage === "unmuted") {
        state.liveMuted = false;
        if (state.liveState !== "OFF") state.voiceStage = "LIVE MIC";
      } else if (stage === "mic_error") {
        state.voiceStage = "ERROR";
      } else if (stage === "mic_started" || stage === "audio_in") {
        if (state.liveState !== "OFF") {
          state.voiceStage = state.liveMuted ? "MUTED" : "LIVE MIC";
        }
      }

      if (stage === "disconnected" || stage === "post_action_frame") {
        state.liveVideo = pickNumber(meta, ["frames_sent"]) ?? state.liveVideo;
        state.liveMic = pickNumber(meta, ["chunks_in"]) ?? state.liveMic;
        state.liveSpeaker = pickNumber(meta, ["chunks_out"]) ?? state.liveSpeaker;
      }
      if (stage === "video_sent" || stage.includes("video")) {
        const frames = pickNumber(meta, ["frames_sent", "frames", "video_frames"]);
        state.liveVideo = frames !== null ? frames : state.liveVideo + 1;
      }
      if (stage === "audio_in" || stage.includes("mic_chunk")) {
        const chunksIn = pickNumber(meta, ["chunks_in", "mic_chunks", "chunks"]);
        state.liveMic = chunksIn !== null ? chunksIn : state.liveMic + 1;
      }
      if (stage === "audio_out" || stage.includes("speaker_chunk")) {
        const chunksOut = pickNumber(meta, ["chunks_out", "speaker_chunks", "chunks"]);
        state.liveSpeaker = chunksOut !== null ? chunksOut : state.liveSpeaker + 1;
      }

      if (stage === "transcript_user") {
        const tx = pickString(meta, ["transcript", "text"]) || detail;
        if (tx) state.lastTranscript = tx;
      }
    }

    // AI provider/model & latency
    if (cat === "AI") {
      const provider = pickString(meta, ["provider", "backend"]);
      const model = pickString(meta, ["model"]);
      if (provider && model) {
        state.lastAiModel = `${provider} / ${model}`;
      } else if (model) {
        state.lastAiModel = model;
      } else if (provider) {
        state.lastAiModel = provider;
      } else {
        const viaMatch = detail.match(/via\s+([a-zA-Z0-9._\-/:]+)/i);
        if (viaMatch && viaMatch[1]) {
          state.lastAiModel = viaMatch[1];
        }
      }

      const latency = pickNumber(meta, ["latency_ms", "ms", "duration_ms", "elapsed_ms"]);
      if (latency !== null) {
        state.lastAiLatencyMs = Math.round(latency);
      } else {
        const msMatch = detail.match(/(\d+(?:\.\d+)?)\s*ms\b/i);
        if (msMatch) {
          state.lastAiLatencyMs = Math.round(Number(msMatch[1]));
        }
      }
    }

    // OS actions
    if (cat === "OS" || (cat === "LIVE" && (stage === "tool_call" || stage === "tool_result"))) {
      const toolName = pickString(meta, ["tool", "action", "name"]) || trace.stage || "action";
      const summary = detail ? `${toolName} — ${detail}` : toolName;
      state.lastOsAction = summary;
    }
  }

  function setBadge(node, text, toneClass) {
    node.textContent = text;
    node.className = `badge ${toneClass}`;
  }

  function renderStatusCards() {
    // 1. Backend / State
    if (state.connected) {
      setBadge(el.backendConnBadge, "CONNECTED", "badge--ok");
      el.brandDot.className = "brand-dot is-ok";
    } else if (state.status === "connecting") {
      setBadge(el.backendConnBadge, "CONNECTING", "badge--amber");
      el.brandDot.className = "brand-dot";
    } else {
      setBadge(el.backendConnBadge, "OFFLINE", "badge--red");
      el.brandDot.className = "brand-dot is-error";
    }

    el.backendStateVal.textContent = state.status;
    el.backendStateVal.className = "status-value";
    if (state.status === "error" || state.status === "offline") {
      el.backendStateVal.classList.add("is-red");
    } else if (state.status === "listening" || state.status === "thinking" || state.status === "working") {
      el.backendStateVal.classList.add("is-amber");
    } else if (state.status === "idle") {
      el.backendStateVal.classList.add("is-ok");
    }

    el.backendModelsVal.textContent = state.providersText;
    el.backendModelsVal.title = state.providersText;

    // 2. Voice / Mic
    let voiceBadgeTone = "badge--neutral";
    if (state.voiceStage === "RECORDING" || state.voiceStage === "LIVE MIC") voiceBadgeTone = "badge--ok";
    else if (state.voiceStage === "TRANSCRIBING") voiceBadgeTone = "badge--blue";
    else if (state.voiceStage === "MUTED") voiceBadgeTone = "badge--amber";
    else if (state.voiceStage === "ERROR") voiceBadgeTone = "badge--red";
    setBadge(el.voiceStageBadge, state.voiceStage, voiceBadgeTone);

    const activeVal = state.peak !== null ? state.peak : state.rms;
    const norm = normalizeAudioLevel(activeVal);
    const pct = activeVal === null ? 0 : Math.min(100, Math.round(Math.pow(norm, 0.55) * 100));
    el.micMeterFill.style.width = `${pct}%`;
    el.micMeterTrack.setAttribute("aria-valuenow", String(pct));

    el.micMeterFill.className = "meter-fill";
    if (activeVal === null || state.isSilence === true || norm < 0.008) {
      el.micMeterFill.classList.add("is-silence");
    } else if (norm < 0.65) {
      el.micMeterFill.classList.add("is-ok");
    } else if (norm < 0.92) {
      el.micMeterFill.classList.add("is-hot");
    } else {
      el.micMeterFill.classList.add("is-clip");
    }

    el.micLevelText.textContent = `Peak ${formatLevelNum(state.peak)} · RMS ${formatLevelNum(state.rms)}`;
    el.micSignalTag.className = "signal-tag";
    if (state.voiceStage === "ERROR") {
      el.micSignalTag.textContent = "MIC ERROR";
      el.micSignalTag.classList.add("is-error");
    } else if (state.voiceStage === "MUTED") {
      el.micSignalTag.textContent = "MUTED";
      el.micSignalTag.classList.add("is-warn");
    } else if (activeVal === null) {
      el.micSignalTag.textContent = "NO DATA";
    } else if (state.isSilence === true || norm < 0.008) {
      el.micSignalTag.textContent = "SILENCE";
      el.micSignalTag.classList.add("is-warn");
    } else {
      el.micSignalTag.textContent = "VOICE OK";
      el.micSignalTag.classList.add("is-ok");
    }

    el.voiceTranscriptVal.textContent = `Heard: ${state.lastTranscript}`;
    el.voiceTranscriptVal.title = state.lastTranscript;

    // 3. Live Mode
    if (state.liveState === "ACTIVE") {
      setBadge(el.liveStateBadge, "ACTIVE", "badge--ok");
    } else if (state.liveState === "CONNECTING") {
      setBadge(el.liveStateBadge, "CONNECTING", "badge--amber");
    } else {
      setBadge(el.liveStateBadge, "OFF", "badge--neutral");
    }
    el.liveMutedBadge.classList.toggle("is-hidden", !state.liveMuted);
    el.liveVideoCount.textContent = String(state.liveVideo);
    el.liveMicCount.textContent = String(state.liveMic);
    el.liveSpeakerCount.textContent = String(state.liveSpeaker);
    el.liveModelVal.textContent = `Model: ${state.liveModel}`;
    el.liveModelVal.title = `Model: ${state.liveModel}`;

    // 4. AI & OS
    el.aiLatencyVal.textContent = state.lastAiLatencyMs !== null ? `${state.lastAiLatencyMs} ms` : "— ms";
    el.aiModelVal.textContent = state.lastAiModel;
    el.aiModelVal.title = state.lastAiModel;
    el.osActionVal.textContent = `OS: ${state.lastOsAction}`;
    el.osActionVal.title = state.lastOsAction;
  }

  function updateCounts() {
    const counts = { ALL: entries.length, VOICE: 0, AI: 0, LIVE: 0, OS: 0, IPC: 0, ERROR: 0 };
    const stats = summarize(entries);
    const errorTotal = stats.issues;
    document.getElementById("clickStats").textContent = summaryText(stats);
    for (const item of entries) {
      const cat = CATEGORIES.includes(item.category) ? item.category : "IPC";
      counts[cat] += 1;
    }
    counts.ERROR = stats.errors;

    el.eventCountPill.textContent = `${entries.length} ${entries.length === 1 ? "event" : "events"}`;
    if (errorTotal > 0) {
      el.errorCountPill.textContent = errorTotal + " distinct " + (errorTotal === 1 ? "error" : "errors");
      el.errorCountPill.title = stats.errors + " error events. Related OS and Live errors count once.";
      el.errorCountPill.classList.remove("is-hidden");
    } else {
      el.errorCountPill.classList.add("is-hidden");
    }

    const countNodes = el.filterGroup.querySelectorAll("[data-count]");
    for (const node of countNodes) {
      const key = node.getAttribute("data-count");
      if (key && key in counts) {
        node.textContent = String(counts[key]);
      }
    }
  }

  function matchesFilter(entry) {
    const q = search.value.trim().toLowerCase();
    if (q && ![entry.category, entry.level, entry.stage, entry.detail, safeMetaString(entry.meta)]
      .join(" ").toLowerCase().includes(q)) return false;
    if (activeFilter === "ALL") return true;
    if (activeFilter === "ERROR") {
      return isError(entry);
    }
    return entry.category === activeFilter;
  }

  function createRowElement(entry) {
    const cat = CATEGORIES.includes(entry.category) ? entry.category : "IPC";
    const lvl = ["info", "ok", "warn", "error"].includes(entry.level) ? entry.level : "info";

    const row = document.createElement("div");
    row.className = `trace-row trace-row--${lvl}`;

    const tsNode = document.createElement("span");
    tsNode.className = "trace-ts";
    tsNode.textContent = formatTimestamp(entry.ts);

    const catNode = document.createElement("span");
    catNode.className = `trace-cat trace-cat--${cat}`;
    catNode.textContent = cat;

    const stageNode = document.createElement("span");
    stageNode.className = "trace-stage";
    stageNode.textContent = entry.stage || "event";
    stageNode.title = entry.stage || "event";

    const bodyNode = document.createElement("div");
    bodyNode.className = "trace-body";

    const detailNode = document.createElement("span");
    detailNode.className = "trace-detail";
    detailNode.textContent = entry.detail || "";
    bodyNode.appendChild(detailNode);

    const metaText = safeMetaString(entry.meta);
    if (metaText) {
      const metaNode = document.createElement("span");
      metaNode.className = "trace-meta";
      metaNode.textContent = metaText;
      bodyNode.appendChild(metaNode);
    }

    row.appendChild(tsNode);
    row.appendChild(catNode);
    row.appendChild(stageNode);
    row.appendChild(bodyNode);
    return row;
  }

  function scrollToBottomIfNeeded() {
    if (!autoScrollPaused && el.feedWrap) {
      el.feedWrap.scrollTop = el.feedWrap.scrollHeight;
    }
  }

  function renderFullFeed() {
    el.feedList.textContent = "";
    const frag = document.createDocumentFragment();
    let shown = 0;
    for (const entry of entries) {
      if (matchesFilter(entry)) {
        frag.appendChild(createRowElement(entry));
        shown += 1;
      }
    }
    el.feedList.appendChild(frag);
    el.feedEmpty.classList.toggle("is-hidden", shown > 0);
    if (shown === 0 && entries.length > 0) {
      el.feedEmpty.textContent = search.value.trim() ? "No matching events." : "No " + activeFilter + " events recorded yet.";
    } else if (entries.length === 0) {
      el.feedEmpty.textContent = "Waiting for FLUX telemetry events... Speak, type a command, or toggle Live Mode.";
    }
    scrollToBottomIfNeeded();
  }

  function appendTrace(rawTrace) {
    if (!rawTrace || typeof rawTrace !== "object") return;
    const entry = {
      seq: rawTrace.seq,
      category: String(rawTrace.category || "IPC").toUpperCase(),
      level: String(rawTrace.level || "info").toLowerCase(),
      stage: String(rawTrace.stage || "event"),
      detail: String(rawTrace.detail || ""),
      meta: rawTrace.meta && typeof rawTrace.meta === "object" ? rawTrace.meta : undefined,
      ts: typeof rawTrace.ts === "number" && Number.isFinite(rawTrace.ts) ? rawTrace.ts : Date.now(),
    };

    entries.push(entry);
    if (entries.length > MAX_ENTRIES) {
      const expired = entries.shift();
      if (matchesFilter(expired)) el.feedList.firstChild?.remove();
      if (!el.feedList.childNodes.length) {
        el.feedEmpty.textContent = "No matching events.";
        el.feedEmpty.classList.remove("is-hidden");
      }
    }

    ingestTraceIntoState(entry);
    renderStatusCards();
    updateCounts();

    if (matchesFilter(entry)) {
      el.feedEmpty.classList.add("is-hidden");
      el.feedList.appendChild(createRowElement(entry));
      scrollToBottomIfNeeded();
    }
  }

  function formatFullLogText() {
    return entries
      .map((item) => {
        const ts = formatTimestamp(item.ts);
        const lvl = String(item.level || "info").toUpperCase();
        const cat = String(item.category || "IPC").toUpperCase();
        const stage = item.stage || "event";
        const meta = safeMetaString(item.meta);
        return meta
          ? `[${ts}] [${cat}/${lvl}] [${stage}] ${item.detail} | ${meta}`
          : `[${ts}] [${cat}/${lvl}] [${stage}] ${item.detail}`;
      })
      .join("\n");
  }

  async function copyFullLog() {
    const text = formatFullLogText() || "(FLUX Activity Monitor log is empty)";
    let copied = false;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(text);
        copied = true;
      }
    } catch {
      copied = false;
    }

    if (!copied) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "true");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try {
        copied = document.execCommand("copy");
      } catch {
        copied = false;
      }
      document.body.removeChild(ta);
    }

    el.btnCopyLog.textContent = copied ? "Copied!" : "Copy Failed";
    el.btnCopyLog.classList.toggle("is-copied", copied);
    window.setTimeout(() => {
      el.btnCopyLog.textContent = "Copy Log";
      el.btnCopyLog.classList.remove("is-copied");
    }, 1500);
  }

  function setPdfStatus(text, tone, titleText) {
    if (!el.pdfExportStatus) return;
    el.pdfExportStatus.className = "export-status";
    if (!text) {
      el.pdfExportStatus.textContent = "";
      el.pdfExportStatus.removeAttribute("title");
      el.pdfExportStatus.classList.add("is-hidden");
      return;
    }
    el.pdfExportStatus.textContent = text;
    el.pdfExportStatus.title = titleText || text;
    if (tone === "busy") el.pdfExportStatus.classList.add("is-busy");
    else if (tone === "ok") el.pdfExportStatus.classList.add("is-ok");
    else if (tone === "error") el.pdfExportStatus.classList.add("is-error");
  }

  function resetPdfButtonState() {
    if (el.btnDownloadPdf) {
      el.btnDownloadPdf.textContent = "Download PDF";
      el.btnDownloadPdf.classList.remove("is-busy", "is-copied", "is-error");
    }
    setPdfStatus("", "");
  }

  function schedulePdfReset(delayMs) {
    if (pdfFeedbackTimer !== null) {
      window.clearTimeout(pdfFeedbackTimer);
    }
    pdfFeedbackTimer = window.setTimeout(() => {
      pdfFeedbackTimer = null;
      if (!isExportingPdf) {
        resetPdfButtonState();
      }
    }, delayMs);
  }

  async function downloadPdfReport() {
    if (isExportingPdf || !el.btnDownloadPdf) return;
    if (pdfFeedbackTimer !== null) {
      window.clearTimeout(pdfFeedbackTimer);
      pdfFeedbackTimer = null;
    }

    const api = window.fluxMonitorApi;
    if (!api || typeof api.exportPdfReport !== "function") {
      el.btnDownloadPdf.textContent = "Unavailable";
      el.btnDownloadPdf.classList.add("is-error");
      setPdfStatus("PDF export requires Electron", "error");
      schedulePdfReset(3000);
      return;
    }

    isExportingPdf = true;
    el.btnDownloadPdf.disabled = true;
    el.btnDownloadPdf.textContent = "Generating PDF...";
    el.btnDownloadPdf.classList.remove("is-copied", "is-error");
    el.btnDownloadPdf.classList.add("is-busy");
    setPdfStatus("Generating PDF...", "busy");

    try {
      const res = await api.exportPdfReport();
      if (res && res.ok) {
        const savedPath = typeof res.path === "string" ? res.path : "";
        const fileName = savedPath ? savedPath.split(/[\\/]/).pop() : "";
        el.btnDownloadPdf.textContent = "Saved PDF!";
        el.btnDownloadPdf.classList.add("is-copied");
        setPdfStatus(fileName ? `Saved: ${fileName}` : "Saved PDF!", "ok", savedPath || "Saved PDF!");
        schedulePdfReset(3500);
      } else if (res && res.cancelled) {
        el.btnDownloadPdf.textContent = "Cancelled";
        setPdfStatus("Cancelled", "neutral");
        schedulePdfReset(1800);
      } else {
        const errMsg = res && typeof res.error === "string" && res.error.trim()
          ? res.error.trim()
          : "PDF export failed";
        el.btnDownloadPdf.textContent = "PDF Failed";
        el.btnDownloadPdf.classList.add("is-error");
        setPdfStatus(`Error: ${errMsg}`, "error", errMsg);
        schedulePdfReset(4500);
      }
    } catch (err) {
      const errMsg = err instanceof Error ? err.message : String(err);
      el.btnDownloadPdf.textContent = "PDF Failed";
      el.btnDownloadPdf.classList.add("is-error");
      setPdfStatus(`Error: ${errMsg}`, "error", errMsg);
      schedulePdfReset(4500);
    } finally {
      isExportingPdf = false;
      el.btnDownloadPdf.disabled = false;
      el.btnDownloadPdf.classList.remove("is-busy");
    }
  }

  function clearAll() {
    entries = [];
    search.value = "";
    if (window.fluxMonitorApi && typeof window.fluxMonitorApi.clearHistory === "function") {
      void window.fluxMonitorApi.clearHistory();
    }
    updateCounts();
    renderFullFeed();
  }

  search.addEventListener("input", renderFullFeed);

  // Event wiring
  el.filterGroup.addEventListener("click", (event) => {
    const btn = event.target.closest(".filter-pill");
    if (!btn) return;
    const cat = btn.getAttribute("data-cat");
    if (!cat || cat === activeFilter) return;
    activeFilter = cat;
    const pills = el.filterGroup.querySelectorAll(".filter-pill");
    for (const pill of pills) {
      const isSelected = pill.getAttribute("data-cat") === activeFilter;
      pill.classList.toggle("is-active", isSelected);
      pill.setAttribute("aria-selected", String(isSelected));
    }
    renderFullFeed();
  });

  el.btnAutoScroll.addEventListener("click", () => {
    autoScrollPaused = !autoScrollPaused;
    el.btnAutoScroll.textContent = autoScrollPaused ? "Auto-Scroll: PAUSED" : "Auto-Scroll: ON";
    el.btnAutoScroll.classList.toggle("is-paused", autoScrollPaused);
    el.btnAutoScroll.setAttribute("aria-pressed", String(autoScrollPaused));
    if (!autoScrollPaused) {
      scrollToBottomIfNeeded();
    }
  });

  el.btnCopyLog.addEventListener("click", () => {
    void copyFullLog();
  });

  if (el.btnDownloadPdf) {
    el.btnDownloadPdf.addEventListener("click", () => {
      void downloadPdfReport();
    });
  }

  el.btnClearLog.addEventListener("click", () => {
    clearAll();
  });

  // Bootstrap from Electron preload API
  async function init() {
    renderStatusCards();
    updateCounts();

    const api = window.fluxMonitorApi;
    if (!api) {
      appendTrace({
        category: "IPC",
        level: "warn",
        stage: "standalone",
        detail: "Running outside Electron preload — live IPC bridge unavailable.",
        ts: Date.now(),
      });
      return;
    }

    const bufferedTraces = [];
    let initialized = false;

    api.onSnapshot((snap) => {
      applySnapshot(snap);
    });

    api.onTrace((trace) => {
      if (!initialized) {
        bufferedTraces.push(trace);
        return;
      }
      appendTrace(trace);
    });

    try {
      const [snap, history] = await Promise.all([api.getSnapshot(), api.getHistory()]);
      if (snap) applySnapshot(snap);
      const seen = new Set();
      const traceKey = (item) => item.seq ?? `${item.ts}|${item.category}|${item.stage}|${item.detail}`;

      if (Array.isArray(history)) {
        for (const item of history) {
          const normalized = {
            seq: item.seq,
            category: String(item.category || "IPC").toUpperCase(),
            level: String(item.level || "info").toLowerCase(),
            stage: String(item.stage || "event"),
            detail: String(item.detail || ""),
            meta: item.meta && typeof item.meta === "object" ? item.meta : undefined,
            ts: typeof item.ts === "number" && Number.isFinite(item.ts) ? item.ts : Date.now(),
          };
          seen.add(traceKey(normalized));
          entries.push(normalized);
          ingestTraceIntoState(normalized);
        }
      }

      initialized = true;
      for (const queued of bufferedTraces) {
        const normalized = {
          seq: queued.seq,
          category: String(queued.category || "IPC").toUpperCase(),
          level: String(queued.level || "info").toLowerCase(),
          stage: String(queued.stage || "event"),
          detail: String(queued.detail || ""),
          meta: queued.meta && typeof queued.meta === "object" ? queued.meta : undefined,
          ts: typeof queued.ts === "number" && Number.isFinite(queued.ts) ? queued.ts : Date.now(),
        };
        if (!seen.has(traceKey(normalized))) {
          entries.push(normalized);
          ingestTraceIntoState(normalized);
        }
      }

      if (entries.length > MAX_ENTRIES) {
        entries = entries.slice(-MAX_ENTRIES);
      }
      if (lastSnapshot) applySnapshot(lastSnapshot);
      renderStatusCards();
      updateCounts();
      renderFullFeed();
    } catch (err) {
      initialized = true;
      appendTrace({
        category: "ERROR",
        level: "error",
        stage: "monitor_init",
        detail: err instanceof Error ? err.message : String(err),
        ts: Date.now(),
      });
    }
  }

  void init();
})();
