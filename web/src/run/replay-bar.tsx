import { clockText, SPEEDS } from "../bundle/clock";
import type { Timeline, View } from "../bundle/timeline";
import type { Replay } from "./use-replay";

const PHASE = {
  waiting: "Not started",
  running: "Running",
  finished: "Checks passed",
  done: "Finished",
} as const;

export function ReplayBar({ tl, view, replay }: { tl: Timeline; view: View; replay: Replay }) {
  return (
    <section
      data-section="replay"
      aria-label="Replay"
      className="board flex flex-wrap items-center gap-x-6 gap-y-4"
    >
      <button type="button" className="btn light" onClick={replay.toggle}>
        {replay.playing ? "Pause" : view.atEnd ? "Replay" : "Play"}
      </button>
      <fieldset className="choices">
        <legend className="sr-only">Speed</legend>
        {SPEEDS.map((speed) => (
          <label key={speed} className="choice">
            <input
              type="radio"
              name="speed"
              checked={replay.speed === speed}
              onChange={() => replay.setSpeed(speed)}
            />
            <span>{speed}×</span>
          </label>
        ))}
      </fieldset>
      <input
        type="range"
        className="scrub min-w-48 flex-1"
        aria-label="Moment in the run"
        min={tl.start}
        max={tl.end}
        // With a numeric step the browser snaps the value to a step counted from min. No run
        // lasts a whole number of steps, so the end could not be held: the page fell out of its
        // final record whenever the scrubber was dragged or keyed to the right edge.
        step="any"
        value={replay.t}
        onChange={(event) => replay.seek(Number(event.target.value))}
      />
      <p className="label tabular-nums text-on-charcoal-2">
        {replay.playing && <span className="dot" />}
        {clockText(replay.t - tl.start)} of {clockText(tl.end - tl.start)}
        {" · "}
        {PHASE[view.state.phase]}
      </p>
    </section>
  );
}
