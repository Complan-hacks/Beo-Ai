import React, { useEffect, useRef, useState } from 'react';
import { Command, Send } from 'lucide-react';

interface HudPill {
  label: string;
  camOn?: boolean;
  dim?: boolean;
  listening?: boolean;
  onClick?: () => void;
  title?: string;
}

interface HudChromeProps {
  hud: {
    state?: string;
    ticker?: string;
    model_slot?: string;
    mic_active?: boolean;
    camera_live?: boolean;
    meeting_active?: boolean;
    active_tasks?: number;
    mute_sfx?: boolean;
  };
  micArmed?: boolean;
  micHearing?: boolean;
  minimizedCards?: Array<{ id: string; title: string; card_type?: string; payload?: Record<string, any> }>;
  commandOpen: boolean;
  onSendCommand: (text: string) => void;
  onRestoreCard: (cardId: string) => void;
  onToggleSfx: () => void;
  onToggleMic: () => void;
}

const BASE_PILL_STYLE: React.CSSProperties = {
  borderRadius: '2px',
  padding: '3px 8px',
  background: 'rgba(10, 10, 12, 0.92)',
  border: '1px solid rgba(255, 255, 255, 0.28)',
  fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
  fontSize: '10px',
  letterSpacing: '0.08em',
  textTransform: 'uppercase',
  color: '#E4E4E7',
  lineHeight: 1.2,
};

const DIM_PILL_STYLE: React.CSSProperties = {
  ...BASE_PILL_STYLE,
  border: '1px solid rgba(255, 255, 255, 0.14)',
  color: '#71717A',
};

const LISTENING_PILL_STYLE: React.CSSProperties = {
  ...BASE_PILL_STYLE,
  border: '1px solid rgba(255, 30, 86, 0.72)',
  color: '#FFFFFF',
  boxShadow: '0 0 10px rgba(255, 30, 86, 0.35)',
};

const CAM_ON_PILL_STYLE: React.CSSProperties = {
  ...BASE_PILL_STYLE,
  background: '#FF1E56',
  borderColor: '#FF1E56',
  color: '#FFFFFF',
  boxShadow: '0 0 12px rgba(255, 30, 86, 0.6)',
};

export default function HudChrome({
  hud,
  micArmed = false,
  micHearing = false,
  minimizedCards = [],
  commandOpen,
  onSendCommand,
  onRestoreCard,
  onToggleSfx,
  onToggleMic,
}: HudChromeProps) {
  const [input, setInput] = useState('');
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (commandOpen) {
      setTimeout(() => inputRef.current?.focus(), 20);
    }
  }, [commandOpen]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = input.trim();
    if (!trimmed) return;
    onSendCommand(trimmed);
    setInput('');
  };

  const stateUpper = String(hud.state || 'idle').toUpperCase();
  const activeCount = Number(hud.active_tasks || 0);
  const tickerText = hud.ticker || `BEO // ${stateUpper}`;

  const voiceLabel = !micArmed ? 'MIC OFF' : micHearing ? 'LISTENING' : 'VOICE';

  const pills: HudPill[] = [
    { label: hud.state === 'error' ? 'STATUS · ERR' : 'STATUS' },
    { label: activeCount > 0 ? `LIVE · ${activeCount}` : 'LIVE' },
    {
      label: hud.camera_live ? 'CAM ON' : 'CAM OFF',
      camOn: Boolean(hud.camera_live),
    },
    {
      label: voiceLabel,
      dim: !micArmed,
      listening: Boolean(micArmed && micHearing),
      onClick: onToggleMic,
      title: micArmed ? 'Click to pause mic listening (triggers chime)' : 'Click to enable mic & audio',
    },
    {
      label: 'MEETING',
      camOn: Boolean(hud.meeting_active),
      onClick: () => fetch('/api/copilot/toggle', { method: 'POST' }).catch(() => {}),
      title: 'Toggle Meeting Copilot (Ctrl+Alt+M)',
    },
    {
      label: hud.mute_sfx ? 'SFX OFF' : 'SFX',
      dim: Boolean(hud.mute_sfx),
      onClick: onToggleSfx,
      title: 'Click to toggle UI audio cues',
    },
  ];

  return (
    <>
      {/* Top-Center Minimized Windows Pill Tray */}
      {minimizedCards.length > 0 && (
        <div
          style={{ position: 'fixed', top: '14px', left: '50%', transform: 'translateX(-50%)', zIndex: 50 }}
          className="flex items-center gap-1.5 max-w-[44vw] overflow-x-auto"
        >
          {minimizedCards.map((c) => {
            const isRunning = c.card_type === 'terminal' && c.payload?.status === 'running';
            return (
              <button
                key={c.id}
                onClick={() => onRestoreCard(c.id)}
                style={BASE_PILL_STYLE}
                className="flex items-center gap-1.5 hover:border-[#FF1E56] hover:text-white whitespace-nowrap transition-colors"
                title="Restore window"
              >
                {isRunning && (
                  <span className="w-1.5 h-1.5 rounded-full bg-[#10B981] animate-pulse shadow-[0_0_6px_#10B981]" />
                )}
                <span>{c.title}</span>
              </button>
            );
          })}
        </div>
      )}

      {/* Top-Right Status Pill Strip */}
      <div
        style={{
          position: 'fixed',
          top: '14px',
          right: '18px',
          zIndex: 50,
          display: 'flex',
          alignItems: 'center',
          gap: '6px',
        }}
      >
        {pills.map((p, idx) => {
          const style = p.camOn
            ? CAM_ON_PILL_STYLE
            : p.listening
              ? LISTENING_PILL_STYLE
              : p.dim
                ? DIM_PILL_STYLE
                : BASE_PILL_STYLE;

          const inner = (
            <span className="inline-flex items-center gap-1.5">
              {p.listening && (
                <span className="w-1.5 h-1.5 rounded-full bg-[#FF1E56] animate-pulse shadow-[0_0_6px_#FF1E56]" />
              )}
              <span>{p.label}</span>
            </span>
          );

          return p.onClick ? (
            <button
              key={idx}
              onClick={p.onClick}
              title={p.title}
              style={style}
              className="cursor-pointer hover:border-white/60 transition-colors"
            >
              {inner}
            </button>
          ) : (
            <span key={idx} style={style}>
              {inner}
            </span>
          );
        })}
      </div>

      {/* Clickable Bottom-Left Micro-Ticker -> Opens Telemetry Card */}
      <button
        onClick={() => fetch('/api/telemetry/open', { method: 'POST' }).catch(() => {})}
        title="Click to open Live Telemetry & Traces"
        style={{
          position: 'fixed',
          bottom: '14px',
          left: '18px',
          zIndex: 40,
          fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
          fontSize: '10px',
          letterSpacing: '0.06em',
          color: 'rgba(255, 255, 255, 0.35)',
          textTransform: 'uppercase',
          maxWidth: '62vw',
          whiteSpace: 'nowrap',
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          background: 'transparent',
          border: 'none',
          padding: 0,
        }}
        className="cursor-pointer hover:text-zinc-200 transition-colors text-left"
      >
        {tickerText}
      </button>

      {/* Hidden-by-Default Floating Command Input (Ctrl+K or Click Orb) */}
      {commandOpen && (
        <form
          onSubmit={handleSubmit}
          style={{
            position: 'fixed',
            bottom: '28px',
            left: '50%',
            transform: 'translateX(-50%)',
            zIndex: 55,
            width: 'min(90vw, 520px)',
            background: 'rgba(10, 10, 12, 0.92)',
            border: '1px solid rgba(255, 30, 86, 0.45)',
            borderRadius: '9999px',
          }}
          className="backdrop-blur-xl flex items-center gap-2.5 px-4 py-2 shadow-[0_0_32px_rgba(255,30,86,0.22)] animate-[fadeIn_140ms_ease-out]"
        >
          <Command className="w-3.5 h-3.5 text-[#FF1E56] shrink-0" />
          <input
            ref={inputRef}
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="Command Beo..."
            className="flex-1 bg-transparent font-mono text-xs text-white placeholder-zinc-500 focus:outline-none"
          />
          <span className="font-mono text-[10px] text-zinc-500 hidden sm:inline">CTRL+K</span>
          <button
            type="submit"
            title="Submit"
            className="p-1.5 rounded-full bg-[#FF1E56] hover:bg-[#FF2A6D] text-white transition-colors"
          >
            <Send className="w-3 h-3" />
          </button>
        </form>
      )}
    </>
  );
}
