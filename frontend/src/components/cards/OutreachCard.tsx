import React, { useEffect, useState } from 'react';
import { Mail, RefreshCw, Send, Trash2 } from 'lucide-react';

interface DraftItem {
  id: string;
  to: string;
  subject: string;
  body: string;
  status?: string;
}

interface OutreachCardProps {
  payload?: {
    batch_id?: string;
    goal?: string;
    drafts?: DraftItem[];
  };
}

export default function OutreachCardBody({ payload = {} }: OutreachCardProps) {
  const batchId = payload.batch_id;
  const [drafts, setDrafts] = useState<DraftItem[]>(payload.drafts || []);
  const [busyId, setBusyId] = useState('');

  useEffect(() => {
    setDrafts(payload.drafts || []);
  }, [payload.drafts]);

  const updateLocal = (idx: number, field: keyof DraftItem, val: string) => {
    setDrafts((prev) => prev.map((d, i) => (i === idx ? { ...d, [field]: val } : d)));
  };

  const syncDraft = async (d: DraftItem) => {
    await fetch(`/api/outreach/${batchId}/draft/${d.id}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ to: d.to, subject: d.subject, body: d.body }),
    });
  };

  const regenerateDraft = async (d: DraftItem) => {
    setBusyId(d.id);
    try {
      await fetch(`/api/outreach/${batchId}/draft/${d.id}/regenerate`, { method: 'POST' });
    } finally {
      setBusyId('');
    }
  };

  const deleteDraft = async (d: DraftItem) => {
    await fetch(`/api/outreach/${batchId}/draft/${d.id}`, { method: 'DELETE' });
  };

  const sendDraft = async (d: DraftItem) => {
    await syncDraft(d);
    await fetch(`/api/outreach/${batchId}/send`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ draft_id: d.id }),
    });
  };

  const sendAll = async () => {
    for (const d of drafts) {
      await syncDraft(d);
    }
    await fetch(`/api/outreach/${batchId}/send`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ draft_id: null }),
    });
  };

  const deleteAll = async () => {
    await fetch(`/api/outreach/${batchId}`, { method: 'DELETE' });
  };

  return (
    <div className="space-y-2.5">
      <div className="flex items-center justify-between gap-2 pb-2 border-b border-white/10">
        <div className="text-[10px] font-mono text-zinc-400 truncate uppercase">GOAL // {payload.goal}</div>
        <div className="flex items-center gap-1.5 shrink-0 font-mono uppercase">
          <button
            onClick={sendAll}
            className="flex items-center gap-1 px-2 py-1 rounded-sm bg-[#10B981]/20 border border-[#10B981]/50 text-[#10B981] hover:bg-[#10B981]/30 text-[10px]"
          >
            <Send className="w-3 h-3" /> Send All
          </button>
          <button
            onClick={deleteAll}
            className="flex items-center gap-1 px-2 py-1 rounded-sm bg-[#FF1E56]/20 border border-[#FF1E56]/50 text-[#FF1E56] hover:bg-[#FF1E56]/30 text-[10px]"
          >
            <Trash2 className="w-3 h-3" /> Delete All
          </button>
        </div>
      </div>

      <div className="space-y-2 max-h-72 overflow-y-auto pr-1">
        {drafts.map((d, idx) => (
          <div key={d.id} className="rounded-sm bg-black/55 border border-white/15 p-2 space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 text-[11px] text-[#00F0FF] min-w-0">
                <Mail className="w-3 h-3 shrink-0" />
                <input
                  value={d.to || ''}
                  onChange={(e) => updateLocal(idx, 'to', e.target.value)}
                  className="bg-transparent border-b border-white/10 focus:border-[#FF1E56] outline-none text-zinc-200 text-xs w-44 font-mono"
                />
              </div>
              <span className="text-[9px] font-mono uppercase tracking-wider px-1.5 py-0.5 rounded-sm bg-white/5 text-zinc-400">
                {d.status || 'draft'}
              </span>
            </div>

            <input
              value={d.subject || ''}
              onChange={(e) => updateLocal(idx, 'subject', e.target.value)}
              placeholder="Subject"
              className="w-full rounded-sm bg-black/70 border border-white/10 px-2 py-1 text-xs text-zinc-100 outline-none focus:border-[#FF1E56]/60"
            />
            <textarea
              rows={3}
              value={d.body || ''}
              onChange={(e) => updateLocal(idx, 'body', e.target.value)}
              className="w-full rounded-sm bg-black/70 border border-white/10 px-2 py-1 text-xs text-zinc-300 outline-none focus:border-[#FF1E56]/60 resize-y"
            />

            <div className="flex items-center justify-end gap-1.5 font-mono uppercase">
              <button
                onClick={() => regenerateDraft(d)}
                disabled={busyId === d.id}
                className="flex items-center gap-1 px-2 py-0.5 rounded-sm bg-white/5 hover:bg-white/10 text-[10px] text-zinc-300"
              >
                <RefreshCw className={`w-2.5 h-2.5 ${busyId === d.id ? 'animate-spin' : ''}`} /> Regenerate
              </button>
              <button
                onClick={() => deleteDraft(d)}
                className="flex items-center gap-1 px-2 py-0.5 rounded-sm bg-white/5 hover:bg-[#FF1E56]/25 text-[10px] text-zinc-400 hover:text-[#FF1E56]"
              >
                <Trash2 className="w-2.5 h-2.5" /> Delete
              </button>
              <button
                onClick={() => sendDraft(d)}
                className="flex items-center gap-1 px-2 py-0.5 rounded-sm bg-[#10B981]/20 border border-[#10B981]/40 text-[10px] text-[#10B981] hover:bg-[#10B981]/30"
              >
                <Send className="w-2.5 h-2.5" /> Send
              </button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
