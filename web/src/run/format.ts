import { ms } from "../bundle/timeline";

/** What the page says for a field the run never recorded. Never a zero and never a blank. */
export const NOT_RECORDED = "not recorded";

const NUMBER = new Intl.NumberFormat("en", { maximumSignificantDigits: 4 });
const WHEN = new Intl.DateTimeFormat("en-GB", {
  dateStyle: "medium",
  timeStyle: "short",
  timeZone: "UTC",
});

const MOST_DIGITS = 10;
const EXACT = new Intl.NumberFormat("en", { maximumSignificantDigits: MOST_DIGITS });

function digitsOf(value: number): number {
  return value.toExponential().split("e")[0].replace(/[-.]/g, "").length;
}

/**
 * A measured value to four significant digits, or to more when four would print a rounder number
 * than the value is: 0.99996 beside a threshold of 1 must not read as 1. Past ten digits the
 * difference is taken for floating-point noise and dropped.
 */
export function num(value: number): string {
  let digits = 4;
  let rounded = Number(value.toPrecision(digits));
  while (digits < MOST_DIGITS && rounded !== value && digitsOf(rounded) < 4) {
    digits++;
    rounded = Number(value.toPrecision(digits));
  }
  // The value is rounded once, above. Formatting the value itself would round it again by
  // another rule, and at a tie the two disagree: 0.999995 would print as 1.
  return EXACT.format(rounded);
}

export function count(value: number | null): string {
  return value === null ? NOT_RECORDED : NUMBER.format(value);
}

/** A length of time in whole seconds, or minutes and seconds from one minute up. */
export function seconds(value: number | null): string {
  if (value === null) return NOT_RECORDED;
  const whole = Math.round(value);
  return whole < 60 ? `${whole} s` : `${Math.floor(whole / 60)} min ${whole % 60} s`;
}

/** A moment as a date and a time in UTC. */
export function when(ts: string): string {
  return `${WHEN.format(ms(ts))} UTC`;
}
