import { afterEach, describe, expect, it, vi } from "vitest";

import { clearDraft, loadDraft, saveDraft } from "./commuteDraft";

const DRAFT = {
  label: "To work", line: "720", direction_id: 0, stop_id: "5397",
  days_of_week: [0, 1, 2, 3, 4], window_start_local: "07:15", window_end_local: "08:00",
}; // prettier-ignore

afterEach(() => {
  vi.restoreAllMocks();
  window.sessionStorage.clear();
});

describe("commute draft", () => {
  it("survives a round trip and can be cleared", () => {
    saveDraft(DRAFT);
    expect(loadDraft()).toEqual(DRAFT);
    clearDraft();
    expect(loadDraft()).toBeNull();
  });

  it.each([
    "not json",
    JSON.stringify({ ...DRAFT, direction_id: "0" }),
    JSON.stringify({ ...DRAFT, days_of_week: ["Mon"] }),
    JSON.stringify({ ...DRAFT, window_start_local: 715 }),
    JSON.stringify(null),
    JSON.stringify([DRAFT]),
  ])("ignores what isn't a draft (%s)", (stored) => {
    window.sessionStorage.setItem("ghostbus.commuteDraft", stored);
    expect(loadDraft()).toBeNull();
  });

  it("never throws when storage is unavailable", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("SecurityError");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("QuotaExceededError");
    });
    vi.spyOn(Storage.prototype, "removeItem").mockImplementation(() => {
      throw new Error("SecurityError");
    });
    expect(() => saveDraft(DRAFT)).not.toThrow();
    expect(loadDraft()).toBeNull();
    expect(() => clearDraft()).not.toThrow();
  });
});
