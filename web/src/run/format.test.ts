import { describe, expect, it } from "vitest";
import { count, num, seconds, when } from "./format";

describe("format", () => {
  it("writes a measured value to four significant digits", () => {
    expect(num(0.42841)).toBe("0.4284");
    expect(num(278.34)).toBe("278.3");
    expect(num(3)).toBe("3");
  });

  it("does not write a value as a rounder number than it is", () => {
    expect(num(0.99996)).toBe("0.99996");
    expect(num(1.00004)).toBe("1.00004");
    expect(num(-0.99996)).toBe("-0.99996");
    expect(num(99.996)).toBe("99.996");
  });

  it("still drops the noise of floating point", () => {
    expect(num(0.1 + 0.2)).toBe("0.3");
    expect(num(421.79999999999995)).toBe("421.8");
    expect(num(0)).toBe("0");
  });

  it("rounds once, so a tie at the cut digit cannot land on a rounder number", () => {
    expect(num(0.999995)).toBe("0.99999");
    expect(num(0.94995)).toBe("0.9499");
    expect(num(8.02995)).toBe("8.0299");
  });

  it("keeps the grouping of a large value", () => {
    expect(num(1234567)).toBe("1,235,000");
    expect(num(12345.678)).toBe("12,350");
  });

  it("says when a number was not recorded", () => {
    expect(count(null)).toBe("not recorded");
    expect(seconds(null)).toBe("not recorded");
    expect(count(0)).toBe("0");
  });

  it("writes a length of time in seconds, then in minutes and seconds", () => {
    expect(seconds(0)).toBe("0 s");
    expect(seconds(45.2)).toBe("45 s");
    expect(seconds(232.8)).toBe("3 min 53 s");
  });

  it("writes a moment in UTC", () => {
    expect(when("2026-12-03T15:56:26.844314Z")).toBe("3 Dec 2026, 15:56 UTC");
  });
});
