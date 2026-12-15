import React, { useState } from 'react';
import { GlanceCardBody, ConfirmationCardBody, WebGL3DCardBody } from './cards/CardWidgets';
import TerminalCardBody from './cards/TerminalCard';
import OutreachCardBody from './cards/OutreachCard';
import TelemetryCardBody from './cards/TelemetryCard';
import MediaViewerCardBody from './cards/MediaViewerCard';

interface WorkspaceCard {
  id: string;
  card_type: string;
  title: string;
  minimized?: boolean;
  payload?: Record<string, any>;
}

interface WorkspaceCanvasProps {
  cards?: WorkspaceCard[];
  onMinimize?: (cardId: string, minimized: boolean) => void;
  onClose?: (cardId: string) => void;
  onConfirm?: (cardId: string, approved: boolean, editedArgs?: Record<string, any>) => void;
  onAction?: (btn: any) => void;
}

// Compact tiling zones keeping >=75-80% of #050505 open negative space & leaving bottom-right clear for 70px orb
const TILE_SLOTS: Array<{ left: string; top: string; width: string; height: string }> = [
  { left: '10%', top: '46%', width: '340px', height: '210px' },
  { left: '44%', top: '24%', width: '280px', height: '250px' },
  { left: '10%', top: '12%', width: '320px', height: '200px' },
  { left: '46%', top: '56%', width: '340px', height: '200px' },
];

function getWindowDimensions(card: WorkspaceCard, slotIndex: number) {
  if (card.card_type === 'webgl3d') {
    return slotIndex === 0
      ? { left: '44%', top: '24%', width: '280px', height: '250px' }
      : TILE_SLOTS[slotIndex % TILE_SLOTS.length];
  }
  if (card.card_type === 'terminal' || card.card_type === 'outreach' || card.card_type === 'telemetry') {
    const base = TILE_SLOTS[slotIndex % TILE_SLOTS.length];
    return { ...base, width: '380px', height: '250px' };
  }
  const base = TILE_SLOTS[slotIndex % TILE_SLOTS.length];
  if (slotIndex === 1) {
    return { ...base, width: '340px', height: '210px' };
  }
  return base;
}

function formatWindowTitle(card: WorkspaceCard): string {
  const rawTitle = String(card.title || '').trim();
  if (rawTitle.includes('//')) return rawTitle.toUpperCase();
  if (card.card_type === 'webgl3d') return rawTitle ? `3D_VIEW // ${rawTitle}`.toUpperCase() : '3D_VIEW';
  if (card.card_type === 'confirmation') return `CONFIRM // ${card.payload?.tool || rawTitle || 'ACTION'}`.toUpperCase();
  if (card.card_type === 'terminal') return `CONPTY // ${rawTitle || 'AGENT'}`.toUpperCase();
  if (card.card_type === 'outreach') return `OUTREACH // ${rawTitle || 'BATCH'}`.toUpperCase();
  if (card.card_type === 'telemetry') return 'TELEMETRY // ENGINE TRACE';
  if (card.card_type === 'media_viewer') return rawTitle ? rawTitle.toUpperCase() : 'MEDIA // ATTACHMENT';
  return rawTitle ? `SHELL // ${rawTitle}`.toUpperCase() : 'SHELL';
}

function FloatingTabWindow({
  card,
  index,
  zIndex,
  onFocus,
  onMinimize,
  onClose,
  onConfirm,
  onAction,
}: {
  card: WorkspaceCard;
  index: number;
  zIndex: number;
  onFocus: () => void;
  onMinimize?: (cardId: string, minimized: boolean) => void;
  onClose?: (cardId: string) => void;
  onConfirm?: (cardId: string, approved: boolean, editedArgs?: Record<string, any>) => void;
  onAction?: (btn: any) => void;
}) {
  const dims = getWindowDimensions(card, index);
  const [delta, setDelta] = useState({ x: 0, y: 0 });
  const [dragging, setDragging] = useState(false);

  const startDrag = (e: React.MouseEvent) => {
    if (e.button !== 0) return;
    onFocus();
    setDragging(true);
    const startX = e.clientX - delta.x;
    const startY = e.clientY - delta.y;

    const onMove = (ev: MouseEvent) => {
      setDelta({ x: ev.clientX - startX, y: ev.clientY - startY });
    };
    const onUp = () => {
      setDragging(false);
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  };

  const isConfirm = card.card_type === 'confirmation';
  const borderColor = isConfirm
    ? card.payload?.access_level === 'destructive'
      ? 'rgba(255, 30, 86, 0.72)'
      : 'rgba(245, 158, 11, 0.72)'
    : 'rgba(255, 255, 255, 0.34)';

  return (
    <div
      onMouseDown={onFocus}
      className="beo-window-pop pointer-events-auto flex flex-col"
      style={{
        position: 'fixed',
        left: dims.left,
        top: dims.top,
        width: dims.width,
        height: dims.height,
        maxWidth: 'calc(100vw - 110px)',
        maxHeight: '62vh',
        transform: `translate3d(${delta.x}px, ${delta.y}px, 0)`,
        zIndex: dragging ? 48 : zIndex,
        borderRadius: '2px',
        background: '#070709',
        border: `1px solid ${borderColor}`,
        overflow: 'hidden',
      }}
    >
      {/* Compact 22px Title Bar */}
      <div
        onMouseDown={startDrag}
        style={{
          height: '22px',
          minHeight: '22px',
          borderBottom: '1px solid rgba(255, 255, 255, 0.16)',
          padding: '0 7px',
        }}
        className="flex items-center justify-between gap-2 cursor-grab active:cursor-grabbing select-none"
      >
        <span
          style={{
            fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
            fontSize: '10px',
            letterSpacing: '0.07em',
            color: '#D4D4D8',
          }}
          className="truncate uppercase"
        >
          {formatWindowTitle(card)}
        </span>

        <div className="flex items-center gap-1 shrink-0 font-mono text-[10px]">
          <button
            onClick={(e) => {
              e.stopPropagation();
              onMinimize?.(card.id, true);
            }}
            title="Minimize to top pill"
            className="w-4 h-4 flex items-center justify-center text-[#71717A] hover:text-white hover:bg-white/10 leading-none"
          >
            _
          </button>
          <button
            onClick={(e) => {
              e.stopPropagation();
              onClose?.(card.id);
            }}
            title="Close window"
            className="w-4 h-4 flex items-center justify-center text-[#71717A] hover:text-[#FF1E56] hover:bg-[#FF1E56]/20 leading-none"
          >
            ×
          </button>
        </div>
      </div>

      {/* Compact Window Body */}
      <div className="p-2 flex-1 overflow-y-auto select-text">
        {card.card_type === 'confirmation' ? (
          <ConfirmationCardBody cardId={card.id} payload={card.payload} onConfirm={onConfirm} />
        ) : card.card_type === 'webgl3d' ? (
          <WebGL3DCardBody payload={card.payload} />
        ) : card.card_type === 'terminal' ? (
          <TerminalCardBody payload={card.payload} />
        ) : card.card_type === 'outreach' ? (
          <OutreachCardBody payload={card.payload} />
        ) : card.card_type === 'telemetry' ? (
          <TelemetryCardBody payload={card.payload} />
        ) : card.card_type === 'media_viewer' ? (
          <MediaViewerCardBody payload={card.payload} />
        ) : (
          <GlanceCardBody payload={card.payload} onAction={onAction} />
        )}
      </div>
    </div>
  );
}

export default function WorkspaceCanvas({
  cards = [],
  onMinimize,
  onClose,
  onConfirm,
  onAction,
}: WorkspaceCanvasProps) {
  const [focusOrder, setFocusOrder] = useState<string[]>([]);
  const visibleFloatingCards = cards.filter((c) => !c.minimized && c.card_type !== 'camera_ar');

  const bringToFront = (cardId: string) => {
    setFocusOrder((prev) => [...prev.filter((id) => id !== cardId), cardId]);
  };

  if (visibleFloatingCards.length === 0) return null;

  return (
    <div className="fixed inset-0 z-20 pointer-events-none">
      {visibleFloatingCards.map((card, idx) => {
        const focusIdx = focusOrder.indexOf(card.id);
        const zIndex = focusIdx === -1 ? 24 + idx : 30 + focusIdx;
        return (
          <FloatingTabWindow
            key={card.id}
            card={card}
            index={idx}
            zIndex={zIndex}
            onFocus={() => bringToFront(card.id)}
            onMinimize={onMinimize}
            onClose={onClose}
            onConfirm={onConfirm}
            onAction={onAction}
          />
        );
      })}
    </div>
  );
}
