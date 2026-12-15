import React, { useState } from 'react';
import { FileText, ZoomIn, ZoomOut, Maximize2 } from 'lucide-react';

interface MediaViewerProps {
  payload?: {
    filename?: string;
    url?: string;
    data_b64?: string;
    mime_type?: string;
    media_kind?: 'image' | 'document' | string;
    sender?: string;
    source_domain?: string;
  };
}

export default function MediaViewerCardBody({ payload = {} }: MediaViewerProps) {
  const [zoom, setZoom] = useState(1);
  const mime = payload.mime_type || 'image/png';
  const src = payload.data_b64
    ? payload.data_b64.startsWith('data:')
      ? payload.data_b64
      : `data:${mime};base64,${payload.data_b64}`
    : payload.url || '';
  const isDoc = payload.media_kind === 'document' || (payload.filename || '').toLowerCase().endsWith('.pdf');

  return (
    <div className="flex flex-col h-full gap-1.5 font-mono text-[10px] text-[#D4D4D8]">
      <div className="flex items-center justify-between gap-2 shrink-0">
        <div className="truncate text-[#A1A1AA]">
          {payload.sender ? `FROM: ${payload.sender}` : payload.source_domain?.toUpperCase() || 'ATTACHMENT'}
        </div>
        <div className="flex items-center gap-1">
          <button
            onClick={() => setZoom((z) => Math.max(0.5, Number((z - 0.25).toFixed(2))))}
            title="Zoom Out"
            className="px-1.5 py-0.5 rounded-[2px] border border-white/20 bg-white/5 hover:border-white/45 text-[#E4E4E7]"
          >
            <ZoomOut className="w-3 h-3" />
          </button>
          <button
            onClick={() => setZoom(1)}
            title="Fit"
            className="px-1.5 py-0.5 rounded-[2px] border border-white/20 bg-white/5 hover:border-white/45 text-[#E4E4E7]"
          >
            <Maximize2 className="w-3 h-3" />
          </button>
          <button
            onClick={() => setZoom((z) => Math.min(2.5, Number((z + 0.25).toFixed(2))))}
            title="Zoom In"
            className="px-1.5 py-0.5 rounded-[2px] border border-white/20 bg-white/5 hover:border-white/45 text-[#E4E4E7]"
          >
            <ZoomIn className="w-3 h-3" />
          </button>
        </div>
      </div>

      <div className="flex-1 min-h-[160px] border border-white/15 bg-[#050505] overflow-auto flex items-center justify-center p-1">
        {isDoc ? (
          <div className="flex flex-col items-center justify-center gap-2 text-center p-3">
            <FileText className="w-7 h-7 text-[#FF1E56]" />
            <div className="text-[11px] text-white">{payload.filename || 'Document'}</div>
            {src && (
              <a
                href={src}
                target="_blank"
                rel="noreferrer"
                className="px-2 py-0.5 rounded-[2px] border border-[#FF1E56]/60 text-[#FF1E56] hover:bg-[#FF1E56]/15"
              >
                OPEN DOCUMENT
              </a>
            )}
          </div>
        ) : src ? (
          <img
            src={src}
            alt={payload.filename || 'Attachment'}
            style={{ transform: `scale(${zoom})`, transformOrigin: 'center center', transition: 'transform 140ms ease' }}
            className="max-w-full max-h-full object-contain select-none"
          />
        ) : (
          <div className="text-[#71717A] text-[10px] uppercase tracking-wider">
            {payload.filename || 'NO PREVIEW DATA'}
          </div>
        )}
      </div>
    </div>
  );
}
