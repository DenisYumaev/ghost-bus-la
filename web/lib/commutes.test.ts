import { describe, expect, it } from "vitest";

import { HHMM, daysLabel, unprintable, windowLabel } from "./commutes";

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

describe("unprintable (the API's str.isprintable rule)", () => {
  it.each(["To work", "Café ☕", "", "Line 2 → Union Station"])("accepts %j", (text) => {
    expect(unprintable(text)).toBe(false);
  });
  it.each(["a\tb", "a\u0000b", "a\u200Bb", "👩\u200D💻", "a\u00A0b", "a\u2028b", "\uD800"])(
    "refuses %j",
    (text) => {
      expect(unprintable(text)).toBe(true);
    },
  );
});

describe("HHMM", () => {
  it.each(["00:00", "07:15", "23:59"])("accepts %s", (v) => expect(HHMM.test(v)).toBe(true));
  it.each(["", "7:15", "24:00", "07:15:00", "07:60"])("refuses %j", (v) =>
    expect(HHMM.test(v)).toBe(false),
  );
});
