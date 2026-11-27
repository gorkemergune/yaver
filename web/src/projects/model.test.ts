import { describe, expect, it } from "vitest";

import { daysBetween, dueTone, isOpen, relativeDays, shortDate } from "./model";

describe("projects model", () => {
  it("counts local days across months and years", () => {
    expect(daysBetween("2026-11-28", "2026-11-28")).toBe(0);
    expect(daysBetween("2026-11-28", "2026-12-04")).toBe(6);
    expect(daysBetween("2026-12-30", "2027-01-02")).toBe(3);
    expect(daysBetween("2026-11-28", "2026-11-25")).toBe(-3);
  });

  it("words and colours a deliverable by how close it is", () => {
    expect(relativeDays(0)).toBe("bugün");
    expect(relativeDays(1)).toBe("yarın");
    expect(relativeDays(5)).toBe("5 gün sonra");
    expect(relativeDays(-2)).toBe("2 gün geçti");
    expect(dueTone(1)).toBe("today");
    expect(dueTone(7)).toBe("soon");
    expect(dueTone(8)).toBe("later");
  });

  it("formats dates without the year", () => {
    expect(shortDate("2026-12-04")).toBe("4 Aralık");
    expect(shortDate("2027-01-20")).toBe("20 Ocak");
  });

  it("paused projects are still open", () => {
    expect(isOpen({ status: "paused" })).toBe(true);
    expect(isOpen({ status: "dropped" })).toBe(false);
  });
});
