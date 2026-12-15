import React, { useState } from 'react';
import { Activity, Cpu, Database, Brain, ChevronDown, ChevronRight } from 'lucide-react';

interface TelemetryPayload {
  latency_waterfall?: Record<string, number>;
  active_slot?: string;
  routing_tier?: string;
  tokens_per_sec?: number;
  total_tokens?: number;
  last_latency_ms?: number;
  cpu_percent?: number;
  ram_process_mb?: number;
  estimated_cost_saved_usd?: number;
  rag_trace?: {
    bm25_hits?: number;
    vec_pool?: number;
    returned?: Array<{
      source: string;
      chunk_index: number;
      bm25_rank?: number | null;
      vec_rank?: number | null;
      rrf: number;
      cos: number;
    }>;
  };
  reflection_lessons?: Array<{ trigger: string; fix: string; confidence: number }>;
}

export default function TelemetryCardBody({ payload = {} }: { payload?: TelemetryPayload }) {
  const [traceOpen, setTraceOpen] = useState(false);
  const stages = payload.latency_waterfall || {};
  const maxMs = Math.max(100, ...Object.values(stages));
  const lessons = payload.reflection_lessons || [];
  const ragReturned = payload.rag_trace?.returned || [];

  return (
    <div className="space-y-2.5 text-xs">
      <div className="grid grid-cols-3 gap-2">
        <div className="rounded-sm bg-black/55 border border-white/15 p-2">
          <div className="text-[10px] font-mono uppercase text-zinc-400 flex items-center gap-1">
            <Cpu className="w-3 h-3 text-[#00F0FF]" /> CPU / RAM
          </div>
          <div className="text-xs font-mono font-semibold text-zinc-100 mt-1">
            {payload.cpu_percent ?? 0}% · {payload.ram_process_mb ?? 0}MB
          </div>
        </div>
        <div className="rounded-sm bg-black/55 border border-white/15 p-2">
          <div className="text-[10px] font-mono uppercase text-zinc-400">Tokens / Sec</div>
          <div className="text-xs font-mono font-semibold text-[#00F0FF] mt-1">
            {payload.tokens_per_sec ?? 0} tok/s
          </div>
        </div>
        <div className="rounded-sm bg-black/55 border border-white/15 p-2">
          <div className="text-[10px] font-mono uppercase text-zinc-400">Cloud Saved</div>
          <div className="text-xs font-mono font-semibold text-[#10B981] mt-1">
            ${payload.estimated_cost_saved_usd ?? 0}
          </div>
        </div>
      </div>

      {/* Latency Waterfall */}
      <div className="rounded-sm bg-black/50 border border-white/15 p-2.5 space-y-1.5">
        <div className="flex items-center justify-between text-[10px] font-mono uppercase text-zinc-300">
          <span className="flex items-center gap-1.5">
            <Activity className="w-3 h-3 text-[#FF1E56]" /> Latency Waterfall
          </span>
          <span className="text-[9px] text-zinc-400 truncate max-w-[190px]">{payload.active_slot}</span>
        </div>
        {['wake', 'stt', 'route', 'llm', 'tts'].map((st) => {
          const val = Number(stages[st] || 0);
          const pct = Math.min(100, Math.round((val / maxMs) * 100));
          return (
            <div key={st} className="flex items-center gap-2 text-[10px] font-mono">
              <span className="w-10 uppercase text-zinc-400">{st}</span>
              <div className="flex-1 h-1.5 bg-white/5 overflow-hidden">
                <div className="h-full bg-[#FF1E56]" style={{ width: `${pct}%` }} />
              </div>
              <span className="w-14 text-right text-zinc-300">{val.toFixed(0)}ms</span>
            </div>
          );
        })}
      </div>

      {/* Collapsible Turn Trace Inspector */}
      <div className="rounded-sm bg-black/50 border border-white/15">
        <button
          onClick={() => setTraceOpen((o) => !o)}
          className="w-full flex items-center justify-between px-2.5 py-2 text-[10px] font-mono uppercase text-zinc-300 hover:text-white"
        >
          <span className="flex items-center gap-1.5">
            {traceOpen ? <ChevronDown className="w-3 h-3 text-[#FF1E56]" /> : <ChevronRight className="w-3 h-3 text-[#FF1E56]" />}
            Turn Trace Inspector · Tier: {payload.routing_tier || 'fast'}
          </span>
          <span className="text-[9px] text-zinc-500">
            RAG:{ragReturned.length} · Lessons:{lessons.length}
          </span>
        </button>

        {traceOpen && (
          <div className="px-2.5 pb-2.5 space-y-2 border-t border-white/10 pt-2">
            <div>
              <div className="text-[10px] font-mono uppercase text-zinc-300 flex items-center gap-1.5 mb-1">
                <Database className="w-3 h-3 text-[#00F0FF]" /> Retrieved Hybrid RAG Chunks
              </div>
              {ragReturned.length === 0 ? (
                <div className="text-[10px] font-mono text-zinc-500">No recent RAG query traces.</div>
              ) : (
                <div className="space-y-1">
                  {ragReturned.slice(0, 4).map((r, i) => (
                    <div key={i} className="text-[10px] text-zinc-300 flex justify-between font-mono">
                      <span className="truncate">{r.source}#{r.chunk_index}</span>
                      <span className="text-[#00F0FF]">
                        bm25={r.bm25_rank ?? '-'} vec={r.vec_rank ?? '-'} cos={r.cos}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div>
              <div className="text-[10px] font-mono uppercase text-zinc-300 flex items-center gap-1.5 mb-1">
                <Brain className="w-3 h-3 text-[#10B981]" /> Procedural Reflection Lessons
              </div>
              {lessons.length === 0 ? (
                <div className="text-[10px] font-mono text-zinc-500">No procedural lessons injected yet.</div>
              ) : (
                <div className="space-y-1">
                  {lessons.slice(0, 4).map((l, i) => (
                    <div key={i} className="text-[10px] font-mono text-zinc-300 truncate">
                      <span className="text-[#10B981]">[{l.confidence}]</span> {l.trigger}: {l.fix}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
