import { useEffect, useRef, useState } from "react";
import { ExpandedPanel } from "./components/ExpandedPanel";
import { FluxOrb } from "./components/FluxOrb";
import { ScreenAuraOverlay } from "./components/ScreenAuraOverlay";
import { playCue, speakReply, stopSpeaking } from "./services/audio";
import type { FluxSettings, FluxSnapshot } from "./shared/types";

const INITIAL_SNAPSHOT: FluxSnapshot = {
  status: "connecting",
  connected: false,
  paused: false,
  telegramConnected: false,
  liveActive: false,
  liveMuted: false,
  expanded: false,
  auraActive: false,
  auraPreview: false,
  settings: {
    dockEdge: "right",
    alwaysOnTop: true,
    screenAuraEnabled: true,
    auraTheme: "amber",
    voiceReplies: false,
    soundCues: true,
    verticalRatio: 0.5,
  },
  messages: [],
  updateState: {
    supported: false,
    currentVersion: "1.0.0",
    status: "unsupported",
  },
};

export function App() {
  const isAuraRoute = window.location.hash === "#aura";
  const [snapshot, setSnapshot] = useState<FluxSnapshot>(INITIAL_SNAPSHOT);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const settingsRef = useRef<FluxSettings>(INITIAL_SNAPSHOT.settings);

  useEffect(() => {
    settingsRef.current = snapshot.settings;
    document.documentElement.dataset.theme = snapshot.settings.auraTheme;
  }, [snapshot.settings]);

  useEffect(() => {
    if (!window.fluxApi) return;

    void window.fluxApi.getSnapshot().then((initial) => {
      setSnapshot(initial);
    });

    const offSnap = window.fluxApi.onSnapshot((next) => {
      if (next.liveActive) stopSpeaking();
      setSnapshot(next);
    });

    const offFocus = window.fluxApi.onFocusComposer(() => {
      window.setTimeout(() => composerRef.current?.focus(), 60);
    });

    const offSpeech = window.fluxApi.onSpeechReply((text) => {
      if (settingsRef.current.soundCues) playCue("reply");
      if (settingsRef.current.voiceReplies) speakReply(text);
    });

    return () => {
      offSnap();
      offFocus();
      offSpeech();
    };
  }, []);

  if (isAuraRoute) {
    return (
      <ScreenAuraOverlay
        status={snapshot.status}
        auraPreview={snapshot.auraPreview}
        liveActive={snapshot.liveActive}
        theme={snapshot.settings.auraTheme}
      />
    );
  }

  const handleExpand = () => {
    if (snapshot.settings.soundCues) playCue("expand");
    void window.fluxApi?.setExpanded(true);
  };

  const handleCollapse = () => {
    if (snapshot.settings.soundCues) playCue("collapse");
    void window.fluxApi?.setExpanded(false);
  };

  const handleEmergencyStop = () => {
    stopSpeaking();
    if (snapshot.settings.soundCues) playCue("stop");
    void window.fluxApi?.emergencyStop();
  };

  const handleTogglePause = () => {
    const nextPaused = !snapshot.paused;
    if (nextPaused) stopSpeaking();
    void window.fluxApi?.setPaused(nextPaused);
  };

  return (
    <div
      className="stage"
      data-theme={snapshot.settings.auraTheme}
      data-status={snapshot.status}
      data-live={snapshot.liveActive ? "true" : "false"}
    >
      {snapshot.expanded ? (
        <ExpandedPanel
          snapshot={snapshot}
          composerRef={composerRef}
          onSendChat={(text) => void window.fluxApi?.sendChat(text)}
          onAction={(action) => void window.fluxApi?.triggerAction(action)}
          onToggleLive={() => void window.fluxApi?.toggleLive()}
          onToggleLiveMute={() => void window.fluxApi?.setLiveMuted(!snapshot.liveMuted)}
          onTogglePause={handleTogglePause}
          onEmergencyStop={handleEmergencyStop}
          onToggleAuraPreview={() => void window.fluxApi?.setAuraPreview(!snapshot.auraPreview)}
          onUpdateSettings={(patch) => void window.fluxApi?.updateSettings(patch)}
          onCollapse={handleCollapse}
          onClearMessages={() => void window.fluxApi?.clearMessages()}
          onOpenMonitor={() => void window.fluxApi?.openMonitor()}
          onCheckForUpdates={() => void window.fluxApi?.checkForUpdates()}
          onInstallUpdate={() => void window.fluxApi?.installUpdate()}
          onTerminate={() => void window.fluxApi?.terminateApp()}
        />
      ) : (
        <FluxOrb
          status={snapshot.status}
          liveActive={snapshot.liveActive}
          onExpand={handleExpand}
          onMoveBy={(dx, dy) => void window.fluxApi?.moveWindow(dx, dy)}
        />
      )}
    </div>
  );
}
