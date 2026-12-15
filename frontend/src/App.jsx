import React, { useEffect, useMemo, useRef } from 'react';
import BeoOrb from './components/BeoOrb';
import WorkspaceCanvas from './components/WorkspaceCanvas';
import HudChrome from './components/HudChrome';
import CameraAROverlay from './components/cards/CameraARCard';
import { useBeoSocket } from './hooks/useBeoSocket';
import { soundEngine } from './utils/soundEngine';

export default function App() {
  const {
    hud,
    cards,
    commandOpen,
    setCommandOpen,
    micArmed,
    micHearing,
    sendCommand,
    handleConfirm,
    handleCardMinimize,
    handleCardClose,
    handleGlanceAction,
    toggleSfx,
    toggleMic,
  } = useBeoSocket();

  const prevDockedRef = useRef(false);

  const cameraCard = useMemo(
    () => cards.find((c) => c.card_type === 'camera_ar' && !c.minimized),
    [cards]
  );

  const hasOpenWindow = useMemo(
    () => cards.some((c) => !c.minimized) || hud.camera_live,
    [cards, hud.camera_live]
  );

  useEffect(() => {
    if (hasOpenWindow !== prevDockedRef.current) {
      prevDockedRef.current = hasOpenWindow;
      soundEngine.playOrbDock(hasOpenWindow);
    }
  }, [hasOpenWindow]);

  const minimizedCards = useMemo(() => cards.filter((c) => c.minimized), [cards]);

  return (
    <div
      style={{ width: '100vw', height: '100vh', background: '#050505', overflow: 'hidden' }}
      className="relative"
    >
      {/* Full-Screen Camera AR Overlay Behind HUD Chrome */}
      {(hud.camera_live || cameraCard) && <CameraAROverlay payload={cameraCard?.payload || {}} />}

      <HudChrome
        hud={hud}
        micArmed={micArmed}
        micHearing={micHearing}
        minimizedCards={minimizedCards}
        commandOpen={commandOpen}
        onSendCommand={sendCommand}
        onRestoreCard={(id) => handleCardMinimize(id, false)}
        onToggleSfx={toggleSfx}
        onToggleMic={toggleMic}
      />

      <WorkspaceCanvas
        cards={cards}
        onMinimize={handleCardMinimize}
        onClose={handleCardClose}
        onConfirm={handleConfirm}
        onAction={handleGlanceAction}
      />

      <BeoOrb
        hudState={hud.state}
        audioLevel={hud.audio_level}
        docked={hasOpenWindow}
        subtitle={hud.subtitle}
        onClick={() => setCommandOpen((o) => !o)}
      />
    </div>
  );
}
