import React, { Suspense, useMemo, useRef, useState } from 'react';
import { Canvas, useFrame } from '@react-three/fiber';
import { OrbitControls, useGLTF } from '@react-three/drei';
import * as THREE from 'three';

const ACCENT_MAP = {
  crimson: { border: 'border-[#FF1E56]/50', text: 'text-[#FF1E56]', bg: 'bg-[#FF1E56]/10' },
  cyan: { border: 'border-[#00F0FF]/50', text: 'text-[#00F0FF]', bg: 'bg-[#00F0FF]/10' },
  emerald: { border: 'border-[#10B981]/50', text: 'text-[#10B981]', bg: 'bg-[#10B981]/10' },
  amber: { border: 'border-[#F59E0B]/50', text: 'text-[#F59E0B]', bg: 'bg-[#F59E0B]/10' },
};

export function GlanceCardBody({ payload = {}, onAction }) {
  const accent = ACCENT_MAP[payload.accent] || ACCENT_MAP.crimson;
  const pct =
    payload.progress_bar && payload.progress_bar.max > 0
      ? Math.min(100, Math.round((payload.progress_bar.value / payload.progress_bar.max) * 100))
      : 0;

  return (
    <div className="space-y-1.5 text-[13px] leading-snug text-[#D4D4D8]">
      {(payload.header || payload.subtitle) && (
        <div>
          {payload.header && (
            <div className="font-mono text-[11px] font-semibold tracking-wide text-[#E4E4E7]">
              {payload.header}
            </div>
          )}
          {payload.subtitle && (
            <div className="font-mono text-[10px] text-[#71717A] mt-0.5">{payload.subtitle}</div>
          )}
        </div>
      )}

      {Array.isArray(payload.badge_row) && payload.badge_row.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {payload.badge_row.map((b, idx) => {
            const label = typeof b === 'string' ? b : b.label;
            const tone = typeof b === 'object' ? ACCENT_MAP[b.tone] || accent : accent;
            return (
              <span
                key={idx}
                className={`px-1.5 py-0.5 rounded-[2px] font-mono text-[10px] border ${tone.border} ${tone.bg} ${tone.text}`}
              >
                {label}
              </span>
            );
          })}
        </div>
      )}

      {Array.isArray(payload.metric_row) && payload.metric_row.length > 0 && (
        <div className="grid grid-cols-3 gap-1.5">
          {payload.metric_row.map((m, idx) => (
            <div key={idx} className="rounded-[2px] bg-white/[0.02] border border-white/15 px-1.5 py-1">
              <div className="font-mono text-[9px] uppercase tracking-wider text-[#71717A]">{m.label}</div>
              <div className="font-mono text-[11px] font-semibold text-white mt-0.5">{m.value}</div>
              {m.delta && <div className="font-mono text-[9px] text-[#10B981]">{m.delta}</div>}
            </div>
          ))}
        </div>
      )}

      {payload.progress_bar && (
        <div className="space-y-1">
          <div className="flex justify-between font-mono text-[10px] text-[#71717A]">
            <span>{payload.progress_bar.label || 'Progress'}</span>
            <span>{pct}%</span>
          </div>
          <div className="w-full h-1 bg-white/10 overflow-hidden">
            <div className="h-full bg-[#FF1E56] transition-all duration-300" style={{ width: `${pct}%` }} />
          </div>
        </div>
      )}

      {Array.isArray(payload.kv_list) && payload.kv_list.length > 0 && (
        <div className="divide-y divide-white/10 border border-white/15 bg-black/40 font-mono text-[10px]">
          {payload.kv_list.map((kv, idx) => (
            <div key={idx} className="flex justify-between gap-2 px-2 py-1">
              <span className="text-[#71717A] shrink-0">{kv.key}</span>
              <span className="text-[#D4D4D8] text-right break-all">{String(kv.value ?? '')}</span>
            </div>
          ))}
        </div>
      )}

      {payload.table && Array.isArray(payload.table.columns) && (
        <div className="overflow-x-auto border border-white/15 font-mono text-[10px]">
          <table className="w-full text-left border-collapse">
            <thead className="bg-white/[0.04] text-[10px] uppercase text-[#71717A]">
              <tr>
                {payload.table.columns.map((c, i) => (
                  <th key={i} className="px-2 py-1 font-medium">
                    {c}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-white/10">
              {(payload.table.rows || []).map((row, rIdx) => (
                <tr key={rIdx} className="hover:bg-white/[0.03]">
                  {row.map((cell, cIdx) => (
                    <td key={cIdx} className="px-2 py-1 text-[#D4D4D8]">
                      {String(cell ?? '')}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {Array.isArray(payload.bullet_list) && payload.bullet_list.length > 0 && (
        <ul className="space-y-1 font-mono text-[10px] text-[#D4D4D8]">
          {payload.bullet_list.map((item, idx) => (
            <li key={idx} className="flex items-start gap-1.5 leading-snug">
              <span className="mt-1.5 w-1 h-1 rounded-full bg-[#FF1E56] shrink-0" />
              <span className="break-words">{String(item)}</span>
            </li>
          ))}
        </ul>
      )}

      {payload.code_snippet && payload.code_snippet.code && (
        <div className="border border-white/15 bg-black/80 overflow-hidden">
          <div className="px-2 py-0.5 font-mono text-[10px] uppercase tracking-wider text-[#71717A] border-b border-white/10">
            {payload.code_snippet.language || 'log'}
          </div>
          <pre className="p-2 text-[10px] font-mono text-[#D4D4D8] overflow-x-auto whitespace-pre-wrap leading-snug">
            {payload.code_snippet.code}
          </pre>
        </div>
      )}

      {Array.isArray(payload.action_buttons) && payload.action_buttons.length > 0 && (
        <div className="flex flex-wrap gap-1.5 pt-0.5">
          {payload.action_buttons.map((btn, idx) => (
            <button
              key={btn.id || idx}
              onClick={() => onAction?.(btn)}
              className="px-2 py-0.5 rounded-[2px] font-mono text-[10px] bg-[#FF1E56]/20 hover:bg-[#FF1E56]/35 text-white border border-[#FF1E56]/50 transition"
            >
              {btn.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export function ConfirmationCardBody({ cardId, payload = {}, onConfirm }) {
  const initialFields = useMemo(() => {
    if (Array.isArray(payload.fields) && payload.fields.length > 0) {
      return payload.fields;
    }
    return Object.entries(payload.args || {}).map(([k, v]) => ({
      name: k,
      label: k,
      value: typeof v === 'string' ? v : JSON.stringify(v),
      type: String(v || '').length > 60 ? 'textarea' : 'text',
    }));
  }, [payload]);

  const [values, setValues] = useState(() => {
    const out = {};
    for (const f of initialFields) out[f.name] = f.value ?? '';
    return out;
  });

  const handleKeyDown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey && e.target.tagName !== 'TEXTAREA') {
      e.preventDefault();
      onConfirm?.(cardId, true, values);
    } else if (e.key === 'Escape') {
      e.preventDefault();
      onConfirm?.(cardId, false, values);
    }
  };

  const isDestructive = String(payload.access_level || '').toLowerCase() === 'destructive';

  return (
    <div className="space-y-2 text-[13px]" onKeyDown={handleKeyDown}>
      <div className="flex items-center justify-between gap-2">
        <span
          className={[
            'px-1.5 py-0.5 rounded-[2px] font-mono text-[10px] font-semibold uppercase tracking-wider border',
            isDestructive
              ? 'bg-[#FF1E56]/20 border-[#FF1E56]/60 text-[#FF1E56]'
              : 'bg-[#F59E0B]/20 border-[#F59E0B]/60 text-[#F59E0B]',
          ].join(' ')}
        >
          {payload.access_level || 'write'} · {payload.tool || 'action'}
        </span>
      </div>

      {payload.risk_summary && (
        <p className="text-[12px] text-[#D4D4D8] leading-snug bg-white/[0.02] border border-white/15 p-2">
          {payload.risk_summary}
        </p>
      )}

      {initialFields.length > 0 && (
        <div className="space-y-1.5">
          {initialFields.map((f) => (
            <label key={f.name} className="block space-y-0.5">
              <span className="font-mono text-[10px] uppercase tracking-wider text-[#71717A]">{f.label || f.name}</span>
              {f.type === 'textarea' ? (
                <textarea
                  rows={2}
                  value={values[f.name] ?? ''}
                  onChange={(e) => setValues((prev) => ({ ...prev, [f.name]: e.target.value }))}
                  className="w-full rounded-[2px] bg-black/70 border border-white/20 px-2 py-1 font-mono text-[11px] text-white focus:outline-none focus:border-[#FF1E56]"
                />
              ) : (
                <input
                  type={f.type === 'password' ? 'password' : 'text'}
                  value={values[f.name] ?? ''}
                  onChange={(e) => setValues((prev) => ({ ...prev, [f.name]: e.target.value }))}
                  className="w-full rounded-[2px] bg-black/70 border border-white/20 px-2 py-1 font-mono text-[11px] text-white focus:outline-none focus:border-[#FF1E56]"
                />
              )}
            </label>
          ))}
        </div>
      )}

      <div className="flex items-center justify-end gap-1.5 pt-0.5">
        <button
          onClick={() => onConfirm?.(cardId, false, values)}
          className="px-2.5 py-1 rounded-[2px] font-mono text-[10px] bg-white/5 hover:bg-white/15 text-[#D4D4D8] border border-white/20 transition"
        >
          Cancel (Esc)
        </button>
        <button
          onClick={() => onConfirm?.(cardId, true, values)}
          className="px-2.5 py-1 rounded-[2px] font-mono text-[10px] font-semibold bg-[#10B981]/25 hover:bg-[#10B981]/40 text-[#10B981] border border-[#10B981]/50 transition"
        >
          Approve (Enter)
        </button>
      </div>
    </div>
  );
}

const FRESNEL_VERTEX = /* glsl */ `
  varying vec3 vNormal;
  varying vec3 vViewPos;
  void main() {
    vec4 mvPos = modelViewMatrix * vec4(position, 1.0);
    vNormal = normalize(normalMatrix * normal);
    vViewPos = -mvPos.xyz;
    gl_Position = projectionMatrix * mvPos;
  }
`;

const FRESNEL_FRAGMENT = /* glsl */ `
  uniform vec3 uRimColor;
  varying vec3 vNormal;
  varying vec3 vViewPos;
  void main() {
    vec3 normal = normalize(vNormal);
    vec3 viewDir = normalize(vViewPos);
    float fresnel = pow(1.0 - max(0.0, dot(normal, viewDir)), 2.4);
    gl_FragColor = vec4(uRimColor, fresnel * 0.72);
  }
`;

function ProceduralSculpture({ preset = 'torus_knot', wireframe = false }) {
  const groupRef = useRef();

  const fresnelUniforms = useMemo(
    () => ({
      uRimColor: { value: new THREE.Color('#E0F2FE') },
    }),
    []
  );

  useFrame((_, d) => {
    if (groupRef.current) {
      groupRef.current.rotation.y += d * 0.35;
      groupRef.current.rotation.x += d * 0.12;
    }
  });

  const renderGeometry = () =>
    preset === 'icosahedron' ? (
      <icosahedronGeometry args={[1.1, 2]} />
    ) : preset === 'lattice_cube' ? (
      <boxGeometry args={[1.4, 1.4, 1.4, 6, 6, 6]} />
    ) : (
      <torusKnotGeometry args={[1, 0.34, 180, 32]} />
    );

  return (
    <group ref={groupRef} scale={0.78}>
      <mesh>
        {renderGeometry()}
        <meshPhysicalMaterial
          color="#7DD3FC"
          emissive="#38BDF8"
          emissiveIntensity={0.45}
          roughness={0.15}
          metalness={0.1}
          transmission={0.6}
          thickness={0.75}
          ior={1.45}
          transparent
          opacity={0.92}
          wireframe={wireframe}
        />
      </mesh>
      {!wireframe && (
        <mesh scale={1.012}>
          {renderGeometry()}
          <shaderMaterial
            vertexShader={FRESNEL_VERTEX}
            fragmentShader={FRESNEL_FRAGMENT}
            uniforms={fresnelUniforms}
            transparent
            depthWrite={false}
            blending={THREE.AdditiveBlending}
          />
        </mesh>
      )}
    </group>
  );
}

function GltfModelMesh({ url, wireframe = false }) {
  const gltf = useGLTF(url);
  useMemo(() => {
    if (!gltf?.scene) return;
    gltf.scene.traverse((obj) => {
      if (obj.isMesh && obj.material) {
        obj.material.wireframe = Boolean(wireframe);
      }
    });
  }, [gltf, wireframe]);
  return <primitive object={gltf.scene} />;
}

export function WebGL3DCardBody({ payload = {} }) {
  const [wireframe, setWireframe] = useState(Boolean(payload.wireframe));
  const [preset, setPreset] = useState(payload.preset || 'torus_knot');
  const modelUrl = payload.model_url || '';

  return (
    <div className="space-y-1.5 h-full flex flex-col">
      <div className="flex items-center justify-between gap-1 shrink-0">
        {!modelUrl ? (
          <div className="flex gap-1">
            {['torus_knot', 'icosahedron', 'lattice_cube'].map((p) => (
              <button
                key={p}
                onClick={() => setPreset(p)}
                className={[
                  'px-1.5 py-0.5 rounded-[2px] font-mono text-[9px] uppercase border transition',
                  preset === p
                    ? 'border-[#38BDF8]/70 bg-[#38BDF8]/15 text-[#E0F2FE]'
                    : 'border-white/15 text-[#71717A] hover:text-[#D4D4D8]',
                ].join(' ')}
              >
                {p === 'torus_knot' ? 'knot' : p === 'lattice_cube' ? 'cube' : 'ico'}
              </button>
            ))}
          </div>
        ) : (
          <span className="font-mono text-[10px] text-[#38BDF8] truncate max-w-[160px]">{modelUrl}</span>
        )}
        <button
          onClick={() => setWireframe((w) => !w)}
          className="px-1.5 py-0.5 rounded-[2px] font-mono text-[9px] uppercase border border-white/20 bg-white/5 hover:bg-white/10 text-[#D4D4D8]"
        >
          {wireframe ? 'Solid' : 'Wire'}
        </button>
      </div>

      <div className="w-full flex-1 min-h-[168px] overflow-hidden border border-white/15 bg-[#050505]">
        <Canvas camera={{ position: [0, 0, 3.8], fov: 44 }} gl={{ antialias: true }}>
          <color attach="background" args={['#050505']} />
          <ambientLight intensity={0.65} />
          <directionalLight position={[4, 4, 4]} intensity={1.9} color="#E0F2FE" />
          <pointLight position={[-3, -2, 3]} intensity={1.4} color="#38BDF8" />
          {modelUrl ? (
            <Suspense fallback={<ProceduralSculpture preset="icosahedron" wireframe />}>
              <GltfModelMesh url={modelUrl} wireframe={wireframe} />
            </Suspense>
          ) : (
            <ProceduralSculpture preset={preset} wireframe={wireframe} />
          )}
          <OrbitControls enableDamping />
        </Canvas>
      </div>

      {payload.caption && <div className="font-mono text-[10px] text-[#71717A] truncate">{payload.caption}</div>}
    </div>
  );
}
