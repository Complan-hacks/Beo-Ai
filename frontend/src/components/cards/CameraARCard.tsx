import React, { useEffect, useRef, useState } from 'react';
import { Camera } from 'lucide-react';

interface TrackedBox {
  ymin: number;
  xmin: number;
  ymax: number;
  xmax: number;
  label: string;
}

interface CameraARProps {
  payload?: {
    camera_live?: boolean;
    targets?: string[];
    boxes?: TrackedBox[];
  };
}

export default function CameraAROverlay({ payload = {} }: CameraARProps) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [selectedDevice, setSelectedDevice] = useState('');
  const [error, setError] = useState('');

  const boxes = payload.boxes || [];
  const targets = payload.targets || [];

  useEffect(() => {
    let activeStream: MediaStream | null = null;
    async function initCam() {
      try {
        if (!navigator.mediaDevices?.getUserMedia) {
          setError('WEBCAM API UNAVAILABLE');
          return;
        }
        const all = await navigator.mediaDevices.enumerateDevices();
        const cams = all.filter((d) => d.kind === 'videoinput');
        setDevices(cams);
        const devId = selectedDevice || (cams[0]?.deviceId ?? '');
        activeStream = await navigator.mediaDevices.getUserMedia({
          video: devId ? { deviceId: { exact: devId } } : true,
          audio: false,
        });
        if (videoRef.current) {
          videoRef.current.srcObject = activeStream;
        }
        setError('');
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : 'CAMERA PERMISSION DENIED';
        setError(msg.toUpperCase());
      }
    }
    initCam();
    return () => {
      if (activeStream) {
        activeStream.getTracks().forEach((t) => t.stop());
      }
    };
  }, [selectedDevice]);

  // Periodically capture frame for Vision AR grounding while targets are tracked
  useEffect(() => {
    if (!targets.length) return;
    const timer = setInterval(async () => {
      try {
        const video = videoRef.current;
        if (!video || video.readyState < 2) return;
        const canvas = canvasRef.current || document.createElement('canvas');
        canvas.width = 640;
        canvas.height = 360;
        const ctx = canvas.getContext('2d');
        if (!ctx) return;
        ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
        const blob = await new Promise<Blob | null>((res) =>
          canvas.toBlob((b) => res(b), 'image/jpeg', 0.72)
        );
        if (!blob) return;
        const fd = new FormData();
        fd.append('frame', blob, 'frame.jpg');
        await fetch('/api/vision/frame', { method: 'POST', body: fd });
      } catch {
        // Silent skip when offline
      }
    }, 1600);
    return () => clearInterval(timer);
  }, [targets.join('|')]);

  return (
    <div
      style={{ position: 'fixed', inset: 0, zIndex: 10, background: '#050505' }}
      className="overflow-hidden select-none"
    >
      <video ref={videoRef} autoPlay playsInline muted className="w-full h-full object-cover" />
      <canvas ref={canvasRef} className="hidden" />

      {error && (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 font-mono text-[11px] tracking-widest text-zinc-400">
          <Camera className="w-6 h-6 text-[#FF1E56]" />
          <span>{error}</span>
        </div>
      )}

      {/* Optional compact camera switcher top-left if >1 cam */}
      {devices.length > 1 && (
        <div style={{ position: 'fixed', top: '14px', left: '18px', zIndex: 50 }}>
          <select
            value={selectedDevice}
            onChange={(e) => setSelectedDevice(e.target.value)}
            style={{
              borderRadius: '2px',
              padding: '3px 8px',
              background: 'rgba(10, 10, 12, 0.92)',
              border: '1px solid rgba(255, 255, 255, 0.28)',
              fontFamily: 'monospace',
              fontSize: '10px',
              color: '#E4E4E7',
            }}
          >
            {devices.map((d, i) => (
              <option key={d.deviceId || i} value={d.deviceId}>
                {d.label || `CAM ${i + 1}`}
              </option>
            ))}
          </select>
        </div>
      )}

      {/* Crisp Neon-Crimson Bounding Boxes (normalized 0..1000 -> smooth %) */}
      <div className="pointer-events-none absolute inset-0">
        {boxes.map((b, idx) => {
          const left = Math.max(0, Math.min(98, (b.xmin ?? 0) / 10));
          const top = Math.max(0, Math.min(98, (b.ymin ?? 0) / 10));
          const width = Math.max(2, Math.min(100 - left, ((b.xmax ?? 0) - (b.xmin ?? 0)) / 10));
          const height = Math.max(2, Math.min(100 - top, ((b.ymax ?? 0) - (b.ymin ?? 0)) / 10));
          return (
            <div
              key={`${b.label}-${idx}`}
              style={{
                position: 'absolute',
                left: `${left}%`,
                top: `${top}%`,
                width: `${width}%`,
                height: `${height}%`,
                border: '1.5px solid #FF1E56',
                boxShadow: '0 0 14px rgba(255, 30, 86, 0.5)',
                background: 'rgba(255, 30, 86, 0.14)',
                transition: 'all 220ms cubic-bezier(0.22, 1, 0.36, 1)',
              }}
            >
              <div
                style={{
                  position: 'absolute',
                  top: 0,
                  left: 0,
                  background: '#FF1E56',
                  color: '#FFFFFF',
                  fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
                  fontSize: '9px',
                  fontWeight: 600,
                  letterSpacing: '0.04em',
                  padding: '1px 5px',
                  lineHeight: 1.15,
                  whiteSpace: 'nowrap',
                }}
              >
                {b.label}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
