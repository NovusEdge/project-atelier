import { describe, expect, it } from "vitest";
import { advance, clockText } from "./clock";

describe("advance", () => {
  it("moves replay time by the wall time multiplied by the speed", () => {
    expect(advance(1_000, 100, 1, 99_999)).toBe(1_100);
    expect(advance(1_000, 100, 10, 99_999)).toBe(2_000);
    expect(advance(1_000, 100, 60, 99_999)).toBe(7_000);
  });

  it("stops at the end of the run", () => {
    expect(advance(9_900, 100, 60, 10_000)).toBe(10_000);
  });
});

describe("clockText", () => {
  it("writes minutes and seconds", () => {
    expect(clockText(0)).toBe("0:00");
    expect(clockText(65_000)).toBe("1:05");
    expect(clockText(803_999)).toBe("13:23");
  });

  it("adds hours from one hour up", () => {
    expect(clockText(3_725_000)).toBe("1:02:05");
  });

  it("never goes below zero", () => {
    expect(clockText(-5)).toBe("0:00");
  });
});
