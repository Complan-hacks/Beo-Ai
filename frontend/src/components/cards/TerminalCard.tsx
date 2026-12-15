import React, { useEffect, useRef, useState } from 'react';
import { Terminal as TerminalIcon, Square } from 'lucide-react';
import { Terminal } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';

interface TerminalCardProps {
  payload?: {
    session_id?: string;
    command?: string;
    cwd?: string;
    status?: string;
    buffer?: string;
  };
}

export default function TerminalCardBody({ payload = {} }: TerminalCardProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const termRef = useRef<Terminal | null>(null);
  const [status, setStatus] = useState(payload.status || 'running');
  const sessionId = payload.session_id;

  useEffect(() => {
    setStatus(payload.status || 'running');
  }, [payload.status]);

  useEffect(() => {
    if (!containerRef.current) return;
    const term = new Terminal({
      theme: {
        background: '#050505',
        foreground: '#E4E4E7',
        cursor: '#FF1E56',
        selectionBackground: 'rgba(255,30,86,0.3)',
      },
      fontFamily: 'Consolas, "Cascadia Mono", monospace',
      fontSize: 11.5,
      cursorBlink: true,
      rows: 14,
      convertEol: true,
    });
    const fitAddon = new FitAddon();
    term.loadAddon(fitAddon);
    term.open(containerRef.current);
    try {
      fitAddon.fit();
    } catch {
      // Ignore fit error when container hidden
    }
    if (payload.buffer) {
      term.write(payload.buffer);
    }

    const onTermInput = term.onData(async (data) => {
      if (!sessionId) return;
      try {
        await fetch(`/api/conpty/${sessionId}/input`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ data }),
        });
      } catch {
        // Silent network fallback
      }
    });

    const onWsTerm = (ev: Event) => {
      const detail = (ev as CustomEvent).detail;
      if (detail?.session_id === sessionId && detail?.data) {
        term.write(detail.data);
      }
    };
    window.addEventListener('beo-terminal-output', onWsTerm);
    termRef.current = term;

    return () => {
      window.removeEventListener('beo-terminal-output', onWsTerm);
      onTermInput.dispose();
      term.dispose();
    };
  }, [sessionId]);

  const stopSession = async () => {
    if (!sessionId) return;
    await fetch(`/api/conpty/${sessionId}/kill`, { method: 'POST' });
    setStatus('stopped');
  };

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between text-[11px] text-zinc-400">
        <div className="flex items-center gap-1.5 min-w-0">
          <TerminalIcon className="w-3.5 h-3.5 text-[#00F0FF] shrink-0" />
          <span className="truncate font-mono">{payload.command || 'ConPTY Agent'}</span>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          <span
            className={`px-2 py-0.5 rounded-sm text-[10px] font-mono uppercase border ${
              status === 'running'
                ? 'border-[#10B981]/50 text-[#10B981] bg-[#10B981]/10'
                : 'border-white/15 text-zinc-400'
            }`}
          >
            {status}
          </span>
          {status === 'running' && (
            <button
              onClick={stopSession}
              className="flex items-center gap-1 px-2 py-0.5 rounded-sm bg-[#FF1E56]/20 border border-[#FF1E56]/50 text-[#FF1E56] hover:bg-[#FF1E56]/30 text-[10px] font-mono uppercase"
            >
              <Square className="w-2.5 h-2.5" /> Stop
            </button>
          )}
        </div>
      </div>
      <div
        ref={containerRef}
        className="w-full h-56 rounded-sm overflow-hidden border border-white/15 bg-[#050505] p-1.5"
      />
    </div>
  );
}
