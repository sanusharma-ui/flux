import { useEffect, useRef, useState } from "react";
import { ControlDrawer } from "./components/ControlDrawer";
import { EdgeRail } from "./components/EdgeRail";
import { ScreenAuraOverlay } from "./components/ScreenAuraOverlay";
import { playCue, speakReply, stopSpeaking } from "./services/audio";
import type { FluxSettings, FluxSnapshot } from "./shared/types";

const INITIAL_SNAPSHOT: FluxSnapshot = {
  status: "connecting",
  connected: false,
  paused: false,
  telegramConnected: false,
  expanded: false,
  auraActive: false,
  auraPreview: false,
  settings: {
    dockEdge: "right",
    alwaysOnTop: true,
    screenAuraEnabled: true,
    voiceReplies: false,
    soundCues: true,
    verticalRatio: 0.5,
  },
  messages: [],
};

export function App() {
  const isAuraRoute = window.location.hash === "#aura";
  const [snapshot, setSnapshot] = useState<FluxSnapshot>(INITIAL_SNAPSHOT);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const settingsRef = useRef<FluxSettings>(INITIAL_SNAPSHOT.settings);

  useEffect(() => {
    settingsRef.current = snapshot.settings;
  }, [snapshot.settings]);

  useEffect(() => {
    if (!window.fluxApi) return;

    void window.fluxApi.getSnapshot().then((initial) => {
      setSnapshot(initial);
    });

    const offSnap = window.fluxApi.onSnapshot((next) => {
      setSnapshot(next);
    });

    const offFocus = window.fluxApi.onFocusComposer(() => {
      window.setTimeout(() => composerRef.current?.focus(), 40);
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
    return <ScreenAuraOverlay status={snapshot.status} auraPreview={snapshot.auraPreview} />;
  }

  const toggleExpand = () => {
    const next = !snapshot.expanded;
    if (snapshot.settings.soundCues) playCue(next ? "expand" : "collapse");
    void window.fluxApi?.setExpanded(next);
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

  const dockEdge = snapshot.settings.dockEdge;

  return (
    <div className={`hud-shell hud-shell--${dockEdge} ${snapshot.expanded ? "is-expanded" : "is-collapsed"}`}>
      {dockEdge === "left" && (
        <EdgeRail
          status={snapshot.status}
          paused={snapshot.paused}
          expanded={snapshot.expanded}
          dockEdge={dockEdge}
          onToggleExpand={toggleExpand}
          onListen={() => void window.fluxApi?.triggerAction("listen")}
          onTogglePause={handleTogglePause}
          onEmergencyStop={handleEmergencyStop}
          onNudgeVertical={(delta) => void window.fluxApi?.nudgeVertical(delta)}
        />
      )}

      {snapshot.expanded && (
        <ControlDrawer
          snapshot={snapshot}
          composerRef={composerRef}
          onSendChat={(text) => void window.fluxApi?.sendChat(text)}
          onAction={(action) => void window.fluxApi?.triggerAction(action)}
          onTogglePause={handleTogglePause}
          onEmergencyStop={handleEmergencyStop}
          onToggleAuraPreview={() => void window.fluxApi?.setAuraPreview(!snapshot.auraPreview)}
          onUpdateSettings={(patch) => void window.fluxApi?.updateSettings(patch)}
          onCollapse={() => {
            if (snapshot.settings.soundCues) playCue("collapse");
            void window.fluxApi?.setExpanded(false);
          }}
          onClearMessages={() => void window.fluxApi?.clearMessages()}
          onTerminate={() => void window.fluxApi?.terminateApp()}
        />
      )}

      {dockEdge === "right" && (
        <EdgeRail
          status={snapshot.status}
          paused={snapshot.paused}
          expanded={snapshot.expanded}
          dockEdge={dockEdge}
          onToggleExpand={toggleExpand}
          onListen={() => void window.fluxApi?.triggerAction("listen")}
          onTogglePause={handleTogglePause}
          onEmergencyStop={handleEmergencyStop}
          onNudgeVertical={(delta) => void window.fluxApi?.nudgeVertical(delta)}
        />
      )}
    </div>
  );
}
