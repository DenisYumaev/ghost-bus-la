/**
 * An unfinished commute, kept while a signed-out rider goes to sign in (web spec section 5).
 * `sessionStorage` belongs to this tab and is gone when it closes, which suits a draft: the
 * emailed link opens in this browser, and the verify page saves the draft once signed in. If
 * the link opens on another device the draft isn't there, and the rider fills the form again.
 *
 * Storage can be disabled or full, and its contents are whatever was left there, so every
 * access is guarded and anything that isn't a draft is ignored.
 */
const KEY = "ghostbus.commuteDraft";

/** The body of POST /v1/commutes. */
export type Draft = {
  label: string;
  line: string;
  direction_id: number;
  stop_id: string;
  days_of_week: number[];
  window_start_local: string;
  window_end_local: string;
};

function isDraft(value: unknown): value is Draft {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const v = value as Record<string, unknown>;
  return (
    typeof v.label === "string" &&
    typeof v.line === "string" &&
    typeof v.direction_id === "number" &&
    typeof v.stop_id === "string" &&
    Array.isArray(v.days_of_week) &&
    v.days_of_week.every((d) => typeof d === "number") &&
    typeof v.window_start_local === "string" &&
    typeof v.window_end_local === "string"
  );
}

export function saveDraft(draft: Draft): void {
  try {
    window.sessionStorage.setItem(KEY, JSON.stringify(draft));
  } catch {
    // No storage: the rider fills the form again after signing in.
  }
}

export function loadDraft(): Draft | null {
  try {
    const parsed: unknown = JSON.parse(window.sessionStorage.getItem(KEY) ?? "null");
    return isDraft(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

export function clearDraft(): void {
  try {
    window.sessionStorage.removeItem(KEY);
  } catch {
    // Nothing to clear.
  }
}
