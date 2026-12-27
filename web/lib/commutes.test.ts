import { describe, expect, it } from "vitest";

import { daysLabel, windowLabel } from "./commutes";

describe("daysLabel", () => {
  it.each([
    [[0, 1, 2, 3, 4], "Weekdays"],
    [[5, 6], "Weekends"],
    [[0, 1, 2, 3, 4, 5, 6], "Every day"],
    [[0, 1, 2], "Mon–Wed"],
    [[2, 3, 4, 5], "Wed–Sat"],
    [[0, 2, 4], "Mon, Wed, Fri"],
    [[0, 1], "Mon, Tue"],
    [[6], "Sun"],
    [[0, 1, 2, 4, 5], "Mon, Tue, Wed, Fri, Sat"],
  ])("%j is %s", (days, label) => {
    expect(daysLabel(days)).toBe(label);
  });
});

describe("windowLabel", () => {
  it.each([
    ["07:15", "08:00", "7:15–8:00 AM"],
    ["11:30", "12:30", "11:30 AM–12:30 PM"],
    ["00:00", "01:00", "12:00–1:00 AM"],
    ["12:00", "13:15", "12:00–1:15 PM"],
    ["22:00", "23:59", "10:00–11:59 PM"],
  ])("%s to %s is %s", (start, end, label) => {
    expect(windowLabel(start, end)).toBe(label);
  });
});
