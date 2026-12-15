import React, { useMemo, useRef } from 'react';
import { Canvas, useFrame } from '@react-three/fiber';
import * as THREE from 'three';

interface BeoOrbProps {
  hudState?: string;
  audioLevel?: number;
  docked?: boolean;
  subtitle?: string;
  onClick?: () => void;
}

const STATE_MODES: Record<
  string,
  { core: string; bloom: string; spin: number; orbitalColor: string }
> = {
  idle: { core: '#FF1E56', bloom: '#FF2A6D', spin: 0.45, orbitalColor: '#FFFFFF' },
  listening: { core: '#FF1E56', bloom: '#FF2A6D', spin: 1.5, orbitalColor: '#FFFFFF' },
  thinking: { core: '#FF1E56', bloom: '#00F0FF', spin: 2.3, orbitalColor: '#00F0FF' },
  executing: { core: '#FF1E56', bloom: '#00F0FF', spin: 2.5, orbitalColor: '#00F0FF' },
  confirming: { core: '#F59E0B', bloom: '#FF1E56', spin: 1.1, orbitalColor: '#F59E0B' },
  speaking: { core: '#FF1E56', bloom: '#FF2A6D', spin: 1.75, orbitalColor: '#FFFFFF' },
  error: { core: '#EF4444', bloom: '#FF1E56', spin: 2.8, orbitalColor: '#EF4444' },
};

function PlasmaRingMesh({ hudState = 'idle', audioLevel = 0 }: { hudState: string; audioLevel: number }) {
  const groupRef = useRef<THREE.Group>(null);
  const coreRingRef = useRef<THREE.Mesh>(null);
  const haloRingRef = useRef<THREE.Mesh>(null);
  const orbWire1Ref = useRef<THREE.Mesh>(null);
  const orbWire2Ref = useRef<THREE.Mesh>(null);
  const orbWire3Ref = useRef<THREE.Mesh>(null);
  const sparksRef = useRef<THREE.Points>(null);

  const cfg = STATE_MODES[hudState] || STATE_MODES.idle;

  // Delicate scatter of fine crimson/pink/white micro-particles orbiting the outer edge
  const { sparkPositions, sparkColors, baseAngles, baseRadii, baseZ } = useMemo(() => {
    const count = 72;
    const pos = new Float32Array(count * 3);
    const cols = new Float32Array(count * 3);
    const angles = new Float32Array(count);
    const radii = new Float32Array(count);
    const zs = new Float32Array(count);

    const crimson = new THREE.Color('#FF1E56');
    const hotPink = new THREE.Color('#FF4D88');
    const softRose = new THREE.Color('#FB7185');

    for (let i = 0; i < count; i++) {
      const a = (i / count) * Math.PI * 2 + (i % 5) * 0.06;
      const r = 1.5 + ((i * 19) % 12) * 0.032;
      const z = (((i * 11) % 9) - 4) * 0.04;
      angles[i] = a;
      radii[i] = r;
      zs[i] = z;

      pos[i * 3] = Math.cos(a) * r;
      pos[i * 3 + 1] = Math.sin(a) * r;
      pos[i * 3 + 2] = z;

      const c = i % 3 === 0 ? crimson : i % 2 === 0 ? hotPink : softRose;
      cols[i * 3] = c.r;
      cols[i * 3 + 1] = c.g;
      cols[i * 3 + 2] = c.b;
    }
    return { sparkPositions: pos, sparkColors: cols, baseAngles: angles, baseRadii: radii, baseZ: zs };
  }, []);

  useFrame((state, delta) => {
    const t = state.clock.elapsedTime;
    const amp = Math.min(1, Math.max(0, audioLevel));

    const breath = 1.0 + Math.sin(t * 2.0) * 0.018;
    const audioBoost =
      hudState === 'speaking'
        ? amp * 0.16
        : hudState === 'listening'
          ? 0.03 + amp * 0.14
          : amp * 0.09;
    const ringScale = breath + audioBoost;

    if (groupRef.current) {
      groupRef.current.scale.set(ringScale, ringScale, 1);
    }

    if (coreRingRef.current) {
      coreRingRef.current.rotation.z += delta * 0.1 * cfg.spin;
    }

    if (haloRingRef.current) {
      const haloScale = 1 + (amp > 0.02 ? amp * 0.12 : Math.sin(t * 2.5) * 0.02);
      haloRingRef.current.scale.set(haloScale, haloScale, 1);
    }

    // Three thin tilted white/crimson orbital rings sweeping smoothly into alignment
    if (orbWire1Ref.current) {
      orbWire1Ref.current.rotation.x = 1.12 + Math.sin(t * 0.42) * 0.22;
      orbWire1Ref.current.rotation.y += delta * 0.58 * cfg.spin;
      orbWire1Ref.current.rotation.z += delta * 0.18 * cfg.spin;
    }
    if (orbWire2Ref.current) {
      orbWire2Ref.current.rotation.x = -0.92 + Math.cos(t * 0.48) * 0.24;
      orbWire2Ref.current.rotation.y -= delta * 0.48 * cfg.spin;
      orbWire2Ref.current.rotation.z -= delta * 0.22 * cfg.spin;
    }
    if (orbWire3Ref.current) {
      orbWire3Ref.current.rotation.x = 0.45 + Math.sin(t * 0.36 + 1.2) * 0.28;
      orbWire3Ref.current.rotation.y += delta * 0.42 * cfg.spin;
      orbWire3Ref.current.rotation.z -= delta * 0.28 * cfg.spin;
    }

    if (sparksRef.current) {
      const attr = sparksRef.current.geometry.attributes.position as THREE.BufferAttribute;
      const speedMult =
        hudState === 'listening' ? 1.85 : hudState === 'thinking' || hudState === 'executing' ? 2.4 : 0.75;
      for (let i = 0; i < attr.count; i++) {
        const ang = baseAngles[i] + t * (0.24 + (i % 5) * 0.05) * speedMult;
        const rad = baseRadii[i] + Math.sin(t * 2.1 + i) * 0.025 + amp * 0.13;
        attr.setXYZ(i, Math.cos(ang) * rad, Math.sin(ang) * rad, baseZ[i] + Math.cos(t * 1.4 + i) * 0.035);
      }
      attr.needsUpdate = true;
    }
  });

  return (
    <group ref={groupRef}>
      {/* Thin, high-contrast neon-crimson plasma core ring */}
      <mesh ref={coreRingRef}>
        <torusGeometry args={[1.4, 0.042, 24, 160]} />
        <meshBasicMaterial color={cfg.core} transparent opacity={0.96} />
      </mesh>

      {/* Soft outer radial bloom halo */}
      <mesh ref={haloRingRef}>
        <torusGeometry args={[1.41, 0.11, 24, 160]} />
        <meshBasicMaterial
          color={cfg.bloom}
          transparent
          opacity={hudState === 'speaking' || hudState === 'listening' ? 0.28 + audioLevel * 0.36 : 0.22}
          blending={THREE.AdditiveBlending}
        />
      </mesh>

      {/* Three thin tilted white/crimson orbital rings */}
      <mesh ref={orbWire1Ref} rotation={[1.12, 0.3, 0.1]}>
        <torusGeometry args={[1.64, 0.008, 6, 128]} />
        <meshBasicMaterial color={cfg.orbitalColor} transparent opacity={0.55} />
      </mesh>

      <mesh ref={orbWire2Ref} rotation={[-0.92, -0.4, 0.25]}>
        <torusGeometry args={[1.72, 0.007, 6, 128]} />
        <meshBasicMaterial color="#FF1E56" transparent opacity={0.5} />
      </mesh>

      <mesh ref={orbWire3Ref} rotation={[0.45, 0.85, -0.35]}>
        <torusGeometry args={[1.8, 0.006, 6, 128]} />
        <meshBasicMaterial color="#FF4D88" transparent opacity={0.36} />
      </mesh>

      {/* Fine crimson & pink orbiting micro-particles */}
      <points ref={sparksRef}>
        <bufferGeometry>
          <bufferAttribute
            attach="attributes-position"
            count={sparkPositions.length / 3}
            array={sparkPositions}
            itemSize={3}
          />
          <bufferAttribute
            attach="attributes-color"
            count={sparkColors.length / 3}
            array={sparkColors}
            itemSize={3}
          />
        </bufferGeometry>
        <pointsMaterial
          size={0.042}
          sizeAttenuation
          vertexColors
          transparent
          opacity={0.9}
          blending={THREE.AdditiveBlending}
        />
      </points>
    </group>
  );
}

export default function BeoOrb({
  hudState = 'idle',
  audioLevel = 0,
  docked = false,
  subtitle = '',
  onClick,
}: BeoOrbProps) {
  const isListening = hudState === 'listening' || audioLevel >= 0.04;
  const isActive = hudState === 'thinking' || hudState === 'executing';

  const containerStyle: React.CSSProperties = docked
    ? {
        position: 'fixed',
        width: '70px',
        height: '70px',
        right: '20px',
        bottom: '20px',
        left: 'auto',
        top: 'auto',
        transform: 'translate(0, 0)',
        zIndex: 50,
        transition: 'all 320ms cubic-bezier(0.22, 1, 0.36, 1)',
      }
    : {
        position: 'fixed',
        width: '250px',
        height: '250px',
        left: '50%',
        top: '50%',
        right: 'auto',
        bottom: 'auto',
        transform: 'translate(-50%, -50%)',
        zIndex: 45,
        transition: 'all 320ms cubic-bezier(0.22, 1, 0.36, 1)',
      };

  return (
    <div
      onClick={onClick}
      role="button"
      tabIndex={0}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') onClick?.();
      }}
      title={docked ? 'Click or press Ctrl+K for command input' : 'Click or press Ctrl+K to command Beo'}
      style={containerStyle}
      className="cursor-pointer select-none flex items-center justify-center"
    >
      {/* Subtle Radial Outer Bloom (pure black core inside ring) */}
      <div
        className="pointer-events-none absolute inset-0 rounded-full"
        style={{
          background: isActive
            ? 'radial-gradient(circle, transparent 44%, rgba(255, 30, 86, 0.22) 64%, rgba(0, 240, 255, 0.12) 78%, transparent 92%)'
            : 'radial-gradient(circle, transparent 45%, rgba(255, 30, 86, 0.2) 65%, rgba(255, 42, 109, 0.1) 80%, transparent 92%)',
          filter: `blur(${docked ? 5 : 10}px)`,
        }}
      />

      {/* Live Three.js Ring Canvas */}
      <div className="relative w-full h-full">
        <Canvas camera={{ position: [0, 0, 4.7], fov: 45 }} dpr={[1, 2]} gl={{ alpha: true, antialias: true }}>
          <PlasmaRingMesh hudState={hudState} audioLevel={audioLevel} />
        </Canvas>

        {/* Centered Bold Slightly Italicized "BEO" Emblem + Razor-Thin Laser Reticle */}
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
          <div
            className="absolute left-[20%] right-[20%] h-[1px]"
            style={{
              background: isListening
                ? 'linear-gradient(90deg, transparent, #FF1E56, #FFFFFF, #FF1E56, transparent)'
                : 'linear-gradient(90deg, transparent, rgba(255, 30, 86, 0.65), rgba(255, 255, 255, 0.72), rgba(255, 30, 86, 0.65), transparent)',
              boxShadow: isListening ? '0 0 8px rgba(255, 30, 86, 0.85)' : 'none',
              zIndex: 3,
              transition: 'all 200ms ease',
            }}
          />
          <span
            style={{
              color: '#FFFFFF',
              textShadow: isListening
                ? '0 0 14px rgba(255, 30, 86, 0.9), 0 0 4px rgba(255,255,255,0.6)'
                : '0 0 10px rgba(255, 30, 86, 0.45)',
              letterSpacing: docked ? '0.18em' : '0.3em',
              fontSize: docked ? '10px' : '19px',
              fontWeight: 800,
              fontStyle: 'italic',
              fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
              zIndex: 2,
            }}
          >
            BEO
          </span>
        </div>
      </div>

      {/* Live Subtle Subtitle Under Orb When Centered */}
      {!docked && subtitle && (
        <div
          style={{
            position: 'absolute',
            top: 'calc(100% + 8px)',
            left: '50%',
            transform: 'translateX(-50%)',
            whiteSpace: 'nowrap',
            maxWidth: '72vw',
            overflow: 'hidden',
            textOverflow: 'ellipsis',
            fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace',
            fontSize: '10px',
            letterSpacing: '0.06em',
            color: 'rgba(228, 228, 231, 0.68)',
          }}
        >
          {subtitle}
        </div>
      )}
    </div>
  );
}
