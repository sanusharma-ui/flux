import { useEffect, useRef } from "react";

const WIDTH = 448;
const HEIGHT = 152;

function paint(ctx: CanvasRenderingContext2D, levels: number[], time: number, accent: string) {
  ctx.clearRect(0, 0, WIDTH, HEIGHT);
  ctx.globalCompositeOperation = "lighter";
  const hues = ["#26f5bf", "#38bfff", "#9972ff", accent];
  for (let layer = 0; layer < hues.length; layer++) {
    const level = levels[layer];
    if (level < 0.02) continue;
    const phase = time * (0.002 + layer * 0.0005) + layer * 1.8;
    const peak = 18 + level * 112;
    const floor = HEIGHT - 4;
    const glow = ctx.createLinearGradient(0, floor, 0, floor - peak);
    glow.addColorStop(0, hues[layer]);
    glow.addColorStop(0.58, hues[layer] + "80");
    glow.addColorStop(1, hues[layer] + "00");
    ctx.beginPath();
    ctx.moveTo(0, floor);
    for (let x = 0; x <= WIDTH; x += 2) {
      const t = x / WIDTH;
      const envelope = Math.sin(Math.PI * t);
      const wave = 0.62 + 0.25 * Math.sin(phase + t * 10) + 0.12 * Math.sin(2 * phase - t * 16);
      ctx.lineTo(x, floor - peak * wave * envelope);
    }
    ctx.globalAlpha = level * 0.73;
    ctx.fillStyle = glow;
    ctx.fill();
    ctx.strokeStyle = hues[layer];
    ctx.lineWidth = 2;
    ctx.shadowColor = hues[layer];
    ctx.shadowBlur = 12;
    ctx.stroke();
    ctx.shadowBlur = 0;
  }
}

export function VoiceAurora({ enabled, onActivity }: { enabled: boolean; onActivity: (active: boolean) => void }) {
  const canvas = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const element = canvas.current;
    const ctx = element?.getContext("2d");
    if (!enabled || !element || !ctx || !navigator.mediaDevices?.getUserMedia) return;
    let disposed = false;
    let stream: MediaStream | undefined;
    let audio: AudioContext | undefined;
    let frame = 0;
    let active = false;
    const style = getComputedStyle(element);
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
    const release = () => {
      cancelAnimationFrame(frame);
      stream?.getTracks().forEach(track => track.stop());
      if (audio && audio.state !== "closed") void audio.close();
      ctx.clearRect(0, 0, WIDTH, HEIGHT);
      onActivity(false);
    };

    // The Python voice session owns its own input. This local analyser is
    // never connected to speakers, storage, IPC or the network.
    const start = async () => {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (disposed) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      audio = new AudioContext();
      const analyser = audio.createAnalyser();
      analyser.fftSize = 2048;
      analyser.smoothingTimeConstant = 0.55;
      audio.createMediaStreamSource(stream).connect(analyser);
      if (audio.state === "suspended") await audio.resume();
      if (disposed) return;
      const bins = new Uint8Array(analyser.frequencyBinCount);
      const cuts = [85, 310, 900, 2100, 4200].map(hz => Math.round(hz * analyser.fftSize / analyser.context.sampleRate));
      const levels = [0, 0, 0, 0];
      let last = 0;
      const tick = (time: number) => {
        frame = requestAnimationFrame(tick);
        if (time - last < (reduced.matches ? 100 : 32)) return;
        last = time;
        analyser.getByteFrequencyData(bins);
        for (let i = 0; i < levels.length; i++) {
          let peak = 0;
          for (let bin = cuts[i]; bin < cuts[i + 1]; bin++) peak = Math.max(peak, bins[bin]);
          const target = Math.max(0, (peak - 100) / 155);
          levels[i] += (target - levels[i]) * (target > levels[i] ? 0.65 : 0.22);
        }
        const audible = Math.max(...levels) > 0.055;
        if (active !== audible) {
          active = audible;
          onActivity(active);
          if (!active) ctx.clearRect(0, 0, WIDTH, HEIGHT);
        }
        if (active) paint(ctx, levels, reduced.matches ? 0 : time, style.getPropertyValue("--accent").trim());
      };
      frame = requestAnimationFrame(tick);
    };

    void start().catch(() => { if (!disposed) release(); });
    return () => {
      disposed = true;
      release();
    };
  }, [enabled, onActivity]);

  return <canvas ref={canvas} width={WIDTH} height={HEIGHT} className="voice-aurora" aria-hidden="true" />;
}
