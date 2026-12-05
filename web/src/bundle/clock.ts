export const SPEEDS = [1, 10, 60] as const;
export type Speed = (typeof SPEEDS)[number];

/** Replay time after `elapsedMs` of wall time at `speed`, never past `end`. */
export function advance(t: number, elapsedMs: number, speed: Speed, end: number): number {
  return Math.min(end, t + elapsedMs * speed);
}

/** Length of a span as m:ss, or h:mm:ss from one hour up. */
export function clockText(spanMs: number): string {
  const total = Math.max(0, Math.floor(spanMs / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = String(total % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}
