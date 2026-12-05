import { useEffect, useState } from "react";
import { advance, type Speed } from "../bundle/clock";
import type { Timeline } from "../bundle/timeline";

export type Replay = {
  /** The moment shown, in milliseconds since the epoch. */
  t: number;
  playing: boolean;
  speed: Speed;
  toggle(): void;
  seek(t: number): void;
  setSpeed(speed: Speed): void;
};

const TICK_MS = 100;

/** The replay clock of one run. It opens at the end, on the finished record, and is not playing. */
export function useReplay(tl: Timeline): Replay {
  const [t, setT] = useState(tl.end);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<Speed>(10);

  useEffect(() => {
    if (!playing) return;
    let last = performance.now();
    const timer = setInterval(() => {
      const now = performance.now();
      const elapsed = now - last;
      last = now;
      setT((was) => advance(was, elapsed, speed, tl.end));
    }, TICK_MS);
    return () => clearInterval(timer);
  }, [playing, speed, tl.end]);

  useEffect(() => {
    if (playing && t >= tl.end) setPlaying(false);
  }, [playing, t, tl.end]);

  return {
    t,
    playing,
    speed,
    setSpeed,
    seek: (to) => setT(Math.min(tl.end, Math.max(tl.start, to))),
    toggle: () => {
      // Play at the end starts the run over.
      if (!playing && t >= tl.end) setT(tl.start);
      setPlaying(!playing);
    },
  };
}
