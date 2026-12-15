import { useCallback, useEffect, useRef, useState } from 'react';
import { soundEngine } from '../utils/soundEngine';

export interface HudState {
  state: string;
  audio_level: number;
  subtitle: string;
  ticker: string;
  model_slot: string;
  active_slot?: string;
  mic_active: boolean;
  backend_mic_active?: boolean;
  camera_live: boolean;
  meeting_active?: boolean;
  active_tasks: number;
  mute_sfx: boolean;
}

export interface WorkspaceCard {
  id: string;
  card_type: string;
  title: string;
  minimized?: boolean;
  payload?: Record<string, any>;
}

const INITIAL_HUD: HudState = {
  state: 'idle',
  audio_level: 0,
  subtitle: '',
  ticker: 'BEO // IDLE',
  model_slot: 'Slot 1 · Cloud',
  active_slot: 'cloud',
  mic_active: false,
  backend_mic_active: false,
  camera_live: false,
  meeting_active: false,
  active_tasks: 0,
  mute_sfx: false,
};

function downsampleTo16kInt16(float32: Float32Array, srcRate: number): Int16Array {
  if (!float32.length) return new Int16Array(0);
  const dstRate = 16000;
  if (srcRate === dstRate) {
    const out = new Int16Array(float32.length);
    for (let i = 0; i < float32.length; i++) {
      const s = Math.max(-1, Math.min(1, float32[i]));
      out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    return out;
  }
  const ratio = srcRate / dstRate;
  const outLen = Math.max(1, Math.floor(float32.length / ratio));
  const out = new Int16Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const idx = Math.min(float32.length - 1, Math.floor(i * ratio));
    const s = Math.max(-1, Math.min(1, float32[idx]));
    out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return out;
}

function int16ToBase64(pcm: Int16Array): string {
  const bytes = new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength);
  let bin = '';
  for (let i = 0; i < bytes.length; i++) {
    bin += String.fromCharCode(bytes[i]);
  }
  return btoa(bin);
}

export function useBeoSocket() {
  const [hud, setHud] = useState<HudState>(INITIAL_HUD);
  const [cards, setCards] = useState<WorkspaceCard[]>([]);
  const [commandOpen, setCommandOpen] = useState(false);
  const [micEnabled, setMicEnabled] = useState(false);
  const [micPermitted, setMicPermitted] = useState(false);
  const [browserAudioLevel, setBrowserAudioLevel] = useState(0);
  const [browserHearing, setBrowserHearing] = useState(false);

  const wsRef = useRef<WebSocket | null>(null);
  const prevStateRef = useRef('idle');
  const commandOpenRef = useRef(commandOpen);
  commandOpenRef.current = commandOpen;

  const micStreamRef = useRef<MediaStream | null>(null);
  const micCtxRef = useRef<AudioContext | null>(null);
  const micProcRef = useRef<ScriptProcessorNode | null>(null);
  const micEnabledRef = useRef(false);
  const userPausedMicRef = useRef(false);
  const backendMicRef = useRef(false);
  backendMicRef.current = Boolean(hud.backend_mic_active);

  const sendWs = useCallback((obj: Record<string, any>) => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(obj));
      return true;
    }
    return false;
  }, []);

  const stopBrowserMic = useCallback(() => {
    micEnabledRef.current = false;
    setMicEnabled(false);
    setBrowserHearing(false);
    setBrowserAudioLevel(0);
    if (micProcRef.current) {
      try {
        micProcRef.current.disconnect();
      } catch {
        // ignore
      }
      micProcRef.current = null;
    }
    if (micStreamRef.current) {
      micStreamRef.current.getTracks().forEach((t) => t.stop());
      micStreamRef.current = null;
    }
    if (micCtxRef.current) {
      micCtxRef.current.close().catch(() => {});
      micCtxRef.current = null;
    }
  }, []);

  const startBrowserMic = useCallback(async () => {
    soundEngine.unlock();
    if (micEnabledRef.current && micStreamRef.current) return true;
    if (!navigator.mediaDevices?.getUserMedia) {
      setMicPermitted(false);
      return false;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      const AC =
        window.AudioContext ||
        (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      if (!AC) return false;
      const ctx = new AC();
      if (ctx.state === 'suspended') {
        await ctx.resume().catch(() => {});
      }
      const source = ctx.createMediaStreamSource(stream);
      const proc = ctx.createScriptProcessor(2048, 1, 1);
      const zeroGain = ctx.createGain();
      zeroGain.gain.value = 0;

      let lastLevelTs = 0;
      proc.onaudioprocess = (ev) => {
        if (!micEnabledRef.current) return;
        const ch = ev.inputBuffer.getChannelData(0);
        let sum = 0;
        for (let i = 0; i < ch.length; i++) sum += ch[i] * ch[i];
        const rms = Math.sqrt(sum / Math.max(1, ch.length));
        const lvl = Math.min(1, Math.max(0, Number((rms * 4.5).toFixed(3))));
        const hearing = lvl >= 0.035;
        const now = performance.now();

        if (now - lastLevelTs >= 48) {
          lastLevelTs = now;
          setBrowserAudioLevel(lvl);
          setBrowserHearing(hearing);
          if (!backendMicRef.current && (hearing || lvl === 0)) {
            sendWs({ type: 'mic_level', audio_level: lvl, hearing });
          }
        }

        // Fallback PCM16 chunk bridge to backend when local Windows mic stream isn't active
        if (!backendMicRef.current) {
          const pcm16 = downsampleTo16kInt16(ch, ctx.sampleRate);
          if (pcm16.length > 0) {
            sendWs({
              type: 'mic_audio_chunk',
              pcm16_b64: int16ToBase64(pcm16),
              sample_rate: 16000,
            });
          }
        }
      };

      source.connect(proc);
      proc.connect(zeroGain);
      zeroGain.connect(ctx.destination);

      micStreamRef.current = stream;
      micCtxRef.current = ctx;
      micProcRef.current = proc;
      micEnabledRef.current = true;
      setMicPermitted(true);
      setMicEnabled(true);
      return true;
    } catch {
      setMicPermitted(false);
      setMicEnabled(false);
      return false;
    }
  }, [sendWs]);

  const toggleMic = useCallback(async () => {
    soundEngine.unlock();
    soundEngine.playEndpointChime();
    const currentlyActive = micEnabledRef.current || Boolean(hud.mic_active);
    const nextActive = !currentlyActive;

    if (nextActive) {
      userPausedMicRef.current = false;
      const ok = await startBrowserMic();
      if (!sendWs({ type: 'mic_toggle', active: true })) {
        fetch('/api/voice/toggle', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ active: true }),
        }).catch(() => {});
      }
      if (!ok && !hud.backend_mic_active) {
        setMicEnabled(false);
      }
    } else {
      userPausedMicRef.current = true;
      stopBrowserMic();
      if (!sendWs({ type: 'mic_toggle', active: false })) {
        fetch('/api/voice/toggle', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ active: false }),
        }).catch(() => {});
      }
    }
  }, [hud.mic_active, hud.backend_mic_active, sendWs, startBrowserMic, stopBrowserMic]);

  const upsertCard = useCallback((card: WorkspaceCard) => {
    setCards((prev) => {
      const idx = prev.findIndex((c) => c.id === card.id);
      if (idx === -1) {
        soundEngine.playWindowPop();
        return [...prev, card];
      }
      const next = [...prev];
      next[idx] = card;
      return next;
    });
  }, []);

  const removeCardLocal = useCallback((cardId: string) => {
    setCards((prev) => {
      const next = prev.filter((c) => c.id !== cardId);
      if (next.length !== prev.length) soundEngine.playCardClose();
      return next;
    });
  }, []);

  // Unlock AudioContext + browser mic on first canvas click/gesture
  useEffect(() => {
    const onFirstGesture = () => {
      soundEngine.unlock();
      if (!userPausedMicRef.current && !micEnabledRef.current) {
        startBrowserMic().catch(() => {});
      }
    };
    window.addEventListener('pointerdown', onFirstGesture, { once: true });
    return () => window.removeEventListener('pointerdown', onFirstGesture);
  }, [startBrowserMic]);

  // WebSocket lifecycle
  useEffect(() => {
    let closed = false;
    let reconnectTimer: number | undefined;

    const connect = () => {
      const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      const url = `${proto}//${window.location.host}/ws`;
      const ws = new WebSocket(url);
      wsRef.current = ws;

      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.type === 'snapshot') {
            if (msg.hud) setHud((h) => ({ ...h, ...msg.hud }));
            if (Array.isArray(msg.cards)) setCards(msg.cards);
          } else if (msg.type === 'state_update' && msg.hud) {
            setHud((h) => {
              if (msg.hud.state && msg.hud.state !== prevStateRef.current) {
                prevStateRef.current = msg.hud.state;
                soundEngine.playStateCue(msg.hud.state);
              }
              return { ...h, ...msg.hud };
            });
          } else if (msg.type === 'orb_state') {
            setHud((h) => ({
              ...h,
              state: msg.state ?? h.state,
              audio_level: msg.audio_level ?? h.audio_level,
              mic_active: msg.mic_active ?? h.mic_active,
              backend_mic_active: msg.backend_mic_active ?? h.backend_mic_active,
            }));
          } else if (msg.type === 'audio_level') {
            setHud((h) => ({ ...h, audio_level: msg.audio_level ?? 0 }));
          } else if (msg.type === 'subtitle') {
            setHud((h) => ({ ...h, subtitle: msg.subtitle ?? '' }));
          } else if (msg.type === 'ticker') {
            setHud((h) => ({ ...h, ticker: msg.ticker ?? '' }));
          } else if (msg.type === 'card_upsert' && msg.card) {
            upsertCard(msg.card);
          } else if (msg.type === 'card_remove' && msg.card_id) {
            removeCardLocal(msg.card_id);
          } else if (msg.type === 'sfx') {
            if (msg.cue === 'endpoint' || msg.cue === 'chime') soundEngine.playEndpointChime();
            else if (msg.cue === 'window_pop') soundEngine.playWindowPop();
            else if (msg.cue === 'lock_on') soundEngine.playLockOnTick();
            else if (msg.cue === 'confirm_alert') soundEngine.playConfirmAlert();
            else if (msg.cue === 'orb_dock') soundEngine.playOrbDock(true);
            else if (msg.cue === 'orb_undock') soundEngine.playOrbDock(false);
          } else if (msg.type === 'terminal_output' || (msg.type === 'widget_update' && msg.action === 'append_log')) {
            window.dispatchEvent(new CustomEvent('beo-terminal-output', { detail: msg }));
          } else if (msg.type === 'screen_overlay') {
            window.dispatchEvent(new CustomEvent('beo-screen-overlay', { detail: msg }));
          }
        } catch {
          // Ignore malformed WS frame
        }
      };

      ws.onclose = () => {
        if (!closed) {
          reconnectTimer = window.setTimeout(connect, 1500);
        }
      };
    };

    connect();

    const onKeyShortcuts = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setCommandOpen((o) => !o);
      } else if (e.key === 'Escape' && commandOpenRef.current) {
        setCommandOpen(false);
      } else if (e.ctrlKey && e.altKey && e.key.toLowerCase() === 'm') {
        e.preventDefault();
        fetch('/api/copilot/toggle', { method: 'POST' }).catch(() => {});
      } else if (e.ctrlKey && e.key === 'Enter' && !commandOpenRef.current) {
        fetch('/api/copilot/suggest', { method: 'POST' }).catch(() => {});
      }
    };
    window.addEventListener('keydown', onKeyShortcuts);

    return () => {
      closed = true;
      if (reconnectTimer) window.clearTimeout(reconnectTimer);
      window.removeEventListener('keydown', onKeyShortcuts);
      stopBrowserMic();
      wsRef.current?.close();
    };
  }, [upsertCard, removeCardLocal, stopBrowserMic]);

  const sendCommand = useCallback(async (text: string) => {
    setCommandOpen(false);
    await fetch('/api/command', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    });
  }, []);

  const handleConfirm = useCallback(async (cardId: string, approved: boolean, editedArgs?: Record<string, any>) => {
    if (approved) soundEngine.playLockOnTick();
    else soundEngine.playCardClose();
    await fetch('/api/confirm', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ card_id: cardId, approved, edited_args: editedArgs }),
    });
  }, []);

  const handleCardMinimize = useCallback(async (cardId: string, minimized: boolean) => {
    await fetch(`/api/card/${encodeURIComponent(cardId)}/minimize`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ minimized }),
    });
  }, []);

  const handleCardClose = useCallback(async (cardId: string) => {
    await fetch(`/api/card/${encodeURIComponent(cardId)}`, { method: 'DELETE' });
  }, []);

  const handleGlanceAction = useCallback(
    async (btn: { command?: string }) => {
      if (btn?.command) {
        await sendCommand(btn.command);
      }
    },
    [sendCommand]
  );

  const toggleSfx = useCallback(() => {
    soundEngine.unlock();
    setHud((h) => {
      const next = !h.mute_sfx;
      soundEngine.setMuted(next);
      return { ...h, mute_sfx: next };
    });
  }, []);

  const effectiveAudioLevel = Math.max(Number(hud.audio_level || 0), browserAudioLevel);
  const micHearing =
    browserHearing ||
    hud.state === 'listening' ||
    effectiveAudioLevel >= 0.035;
  const micArmed = !userPausedMicRef.current && (micEnabled || micPermitted || Boolean(hud.mic_active) || Boolean(hud.backend_mic_active));

  return {
    hud: { ...hud, audio_level: effectiveAudioLevel },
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
  };
}
