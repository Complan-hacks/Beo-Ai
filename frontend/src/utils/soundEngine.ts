/**
 * Zero-Latency Web Audio API Synthesized UI Sound Engine for BEO.
 * Uses pure AudioContext oscillators, gain envelopes, and biquad filters.
 * Zero external audio assets or loading lag.
 */

class SoundEngine {
  private ctx: AudioContext | null = null;
  public muted = false;

  private ensureCtx(): AudioContext | null {
    if (this.muted || typeof window === 'undefined') return null;
    if (!this.ctx) {
      const AC =
        window.AudioContext ||
        (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      if (AC) this.ctx = new AC();
    }
    if (this.ctx && this.ctx.state === 'suspended') {
      this.ctx.resume().catch(() => {});
    }
    return this.ctx;
  }

  public setMuted(m: boolean): void {
    this.muted = Boolean(m);
  }

  public unlock(): void {
    this.ensureCtx();
  }

  /**
   * 1. User Finished Speaking (VAD Endpoint Chime):
   * Warm two-note rising bell chime: 587.33 Hz (D5) -> 880.00 Hz (A5),
   * pure sine + soft triangle harmonic with 150ms smooth exponential decay.
   */
  public playEndpointChime(): void {
    const ctx = this.ensureCtx();
    if (!ctx) return;

    const triggerNote = (freq: number, offset: number) => {
      const t0 = ctx.currentTime + offset;
      const oscSine = ctx.createOscillator();
      const oscTri = ctx.createOscillator();
      const gain = ctx.createGain();

      oscSine.type = 'sine';
      oscSine.frequency.setValueAtTime(freq, t0);

      oscTri.type = 'triangle';
      oscTri.frequency.setValueAtTime(freq, t0);

      const triGain = ctx.createGain();
      triGain.gain.setValueAtTime(0.28, t0);

      gain.gain.setValueAtTime(0.0001, t0);
      gain.gain.linearRampToValueAtTime(0.065, t0 + 0.01);
      gain.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.15);

      oscSine.connect(gain);
      oscTri.connect(triGain);
      triGain.connect(gain);
      gain.connect(ctx.destination);

      oscSine.start(t0);
      oscTri.start(t0);
      oscSine.stop(t0 + 0.165);
      oscTri.stop(t0 + 0.165);
    };

    triggerNote(587.33, 0);
    triggerNote(880.0, 0.075);
  }

  /**
   * 2. Floating Window Spawns:
   * Subtle low-mid air thump (140 Hz -> 65 Hz, 75ms) layered with a crisp
   * high-pass glass micro-click (2400 Hz, 25ms).
   */
  public playWindowPop(): void {
    const ctx = this.ensureCtx();
    if (!ctx) return;
    const now = ctx.currentTime;

    // Low-mid air thump (140 Hz -> 65 Hz, 75ms)
    const thump = ctx.createOscillator();
    const thumpGain = ctx.createGain();
    thump.type = 'sine';
    thump.frequency.setValueAtTime(140, now);
    thump.frequency.exponentialRampToValueAtTime(65, now + 0.075);
    thumpGain.gain.setValueAtTime(0.0001, now);
    thumpGain.gain.linearRampToValueAtTime(0.085, now + 0.008);
    thumpGain.gain.exponentialRampToValueAtTime(0.0001, now + 0.075);
    thump.connect(thumpGain);
    thumpGain.connect(ctx.destination);
    thump.start(now);
    thump.stop(now + 0.085);

    // High-pass glass micro-click (2400 Hz, 25ms)
    const click = ctx.createOscillator();
    const hp = ctx.createBiquadFilter();
    const clickGain = ctx.createGain();
    click.type = 'triangle';
    click.frequency.setValueAtTime(2400, now);
    hp.type = 'highpass';
    hp.frequency.setValueAtTime(1800, now);
    clickGain.gain.setValueAtTime(0.0001, now);
    clickGain.gain.linearRampToValueAtTime(0.04, now + 0.003);
    clickGain.gain.exponentialRampToValueAtTime(0.0001, now + 0.025);
    click.connect(hp);
    hp.connect(clickGain);
    clickGain.connect(ctx.destination);
    click.start(now);
    click.stop(now + 0.032);
  }

  /**
   * 3. AR Box Snap / Scan Complete:
   * Clean double digital micro-blip (1320 Hz, two 22ms pulses 35ms apart).
   */
  public playLockOnTick(): void {
    const ctx = this.ensureCtx();
    if (!ctx) return;

    const pulse = (offset: number) => {
      const t0 = ctx.currentTime + offset;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(1320, t0);
      gain.gain.setValueAtTime(0.0001, t0);
      gain.gain.linearRampToValueAtTime(0.045, t0 + 0.003);
      gain.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.022);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(t0);
      osc.stop(t0 + 0.028);
    };

    pulse(0);
    pulse(0.035);
  }

  /**
   * 4. Safety Confirmation Card:
   * Calm, attentive two-pulse warm tone (440 Hz -> 523.25 Hz).
   */
  public playConfirmAlert(): void {
    const ctx = this.ensureCtx();
    if (!ctx) return;

    const tone = (freq: number, offset: number) => {
      const t0 = ctx.currentTime + offset;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'triangle';
      osc.frequency.setValueAtTime(freq, t0);
      gain.gain.setValueAtTime(0.0001, t0);
      gain.gain.linearRampToValueAtTime(0.055, t0 + 0.01);
      gain.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.11);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(t0);
      osc.stop(t0 + 0.12);
    };

    tone(440.0, 0);
    tone(523.25, 0.11);
  }

  /**
   * 5. Orb Docks / Undocks:
   * 65ms soft sine frequency glide (320 -> 190 Hz on dock, 190 -> 320 Hz on return).
   */
  public playOrbDock(docking = true): void {
    const ctx = this.ensureCtx();
    if (!ctx) return;
    const now = ctx.currentTime;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = 'sine';
    osc.frequency.setValueAtTime(docking ? 320 : 190, now);
    osc.frequency.exponentialRampToValueAtTime(docking ? 190 : 320, now + 0.065);
    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.linearRampToValueAtTime(0.04, now + 0.01);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.065);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(now);
    osc.stop(now + 0.075);
  }

  // Compatibility helpers for state transitions
  public playCardOpen(): void {
    this.playWindowPop();
  }

  public playCardClose(): void {
    this.playOrbDock(false);
  }

  public playConfirmApprove(): void {
    this.playLockOnTick();
  }

  public playStateCue(state: string): void {
    if (state === 'confirming') this.playConfirmAlert();
    else if (state === 'listening') this.playEndpointChime();
  }
}

export const soundEngine = new SoundEngine();
