import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { call } = vi.hoisted(() => ({ call: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ call }));

const { CommuteList } = await import("./CommuteList");

const API = "https://api.example.test";
const MORNING = {
  id: "c1", label: "To work", line: "720", line_slug: "720", direction_id: 0, stop_id: "5397",
  days_of_week: [0, 1, 2, 3, 4], window_start_local: "07:15", window_end_local: "08:00",
  active: true, created_at: "2026-12-25T22:40:00Z",
}; // prettier-ignore
const EVENING = {
  ...MORNING,
  id: "c2",
  label: "",
  window_start_local: "17:30",
  window_end_local: "18:30",
};
const LIST = (...commutes: object[]) => ({ ok: true, data: { commutes } });

beforeEach(() => call.mockReset());

function item(name: RegExp) {
  return screen.getByRole("listitem", { name });
}

describe("CommuteList", () => {
  it("lists each commute with its line, stop, days and window", async () => {
    call.mockResolvedValue(LIST(MORNING, EVENING));
    render(<CommuteList apiUrl={API} onSignedOut={() => {}} />);

    await screen.findByText("To work");
    expect(call).toHaveBeenCalledWith(API, "GET", "/v1/commutes");
    const morning = item(/To work/);
    expect(morning.textContent).toContain("Line 720");
    expect(morning.textContent).toContain("stop 5397");
    expect(morning.textContent).toContain("Weekdays, 7:15–8:00 AM");
    // An empty label falls back to the line, so every commute has a name.
    expect(item(/Line 720, 5:30–6:30 PM/)).toBeTruthy();
  });

  it("offers the builder when there are no commutes", async () => {
    call.mockResolvedValue(LIST());
    render(<CommuteList apiUrl={API} onSignedOut={() => {}} />);
    await screen.findByText("You haven't saved a commute yet.");
    expect(screen.getByRole("link", { name: "Add a commute" }).getAttribute("href")).toBe(
      "/alerts/new",
    );
  });

  it("says when the list can't load, and retries", async () => {
    call.mockResolvedValueOnce({ ok: false, status: 503 }).mockResolvedValueOnce(LIST(MORNING));
    render(<CommuteList apiUrl={API} onSignedOut={() => {}} />);
    expect((await screen.findByRole("alert")).textContent).toContain(
      "We couldn't load your commutes.",
    );
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByText("To work");
  });

  it("pauses and resumes a commute", async () => {
    call
      .mockResolvedValueOnce(LIST(MORNING))
      .mockResolvedValueOnce({ ok: true, data: { ...MORNING, active: false } })
      .mockResolvedValueOnce({ ok: true, data: MORNING });
    render(<CommuteList apiUrl={API} onSignedOut={() => {}} />);

    fireEvent.click(await screen.findByRole("button", { name: "Pause alerts for To work" }));
    await screen.findByText("Paused");
    expect(call).toHaveBeenLastCalledWith(
      API,
      "PATCH",
      "/v1/commutes/{commute_id}",
      { active: false },
      { commute_id: "c1" },
    );

    fireEvent.click(screen.getByRole("button", { name: "Resume alerts for To work" }));
    await waitFor(() => expect(screen.queryByText("Paused")).toBeNull());
    expect(call).toHaveBeenLastCalledWith(
      API,
      "PATCH",
      "/v1/commutes/{commute_id}",
      { active: true },
      { commute_id: "c1" },
    );
  });

  it("deletes a commute only after a second step", async () => {
    call
      .mockResolvedValueOnce(LIST(MORNING, EVENING))
      .mockResolvedValueOnce({ ok: true, data: null });
    render(<CommuteList apiUrl={API} onSignedOut={() => {}} />);

    fireEvent.click(await screen.findByRole("button", { name: "Delete To work" }));
    expect(call).toHaveBeenCalledTimes(1);
    const morning = item(/To work/);
    fireEvent.click(within(morning).getByRole("button", { name: "Yes, delete it" }));

    await waitFor(() => expect(screen.queryByText("To work")).toBeNull());
    expect(call).toHaveBeenLastCalledWith(API, "DELETE", "/v1/commutes/{commute_id}", undefined, {
      commute_id: "c1",
    });
    expect(screen.getByRole("status").textContent).toBe("Commute deleted.");
    expect(item(/Line 720/)).toBeTruthy(); // the other one stays
  });

  it("keeps a commute and says so when a change fails", async () => {
    call.mockResolvedValueOnce(LIST(MORNING)).mockResolvedValueOnce({ ok: false, status: 503 });
    render(<CommuteList apiUrl={API} onSignedOut={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: "Pause alerts for To work" }));
    expect((await screen.findByRole("alert")).textContent).toBe(
      "That didn't work. Try again in a few minutes.",
    );
    expect(screen.queryByText("Paused")).toBeNull();
  });

  it("drops a commute that is already gone", async () => {
    call.mockResolvedValueOnce(LIST(MORNING)).mockResolvedValueOnce({ ok: false, status: 404 });
    render(<CommuteList apiUrl={API} onSignedOut={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: "Pause alerts for To work" }));
    await waitFor(() => expect(screen.queryByText("To work")).toBeNull());
  });

  it("hands a lost session back to the account page", async () => {
    const onSignedOut = vi.fn();
    call.mockResolvedValue({ ok: false, status: 401 });
    render(<CommuteList apiUrl={API} onSignedOut={onSignedOut} />);
    await waitFor(() => expect(onSignedOut).toHaveBeenCalled());
  });

  it("says when the limit is reached and hides the add link", async () => {
    const ten = Array.from({ length: 10 }, (_, i) => ({ ...MORNING, id: `c${i}`, label: `C${i}` }));
    call.mockResolvedValue(LIST(...ten));
    render(<CommuteList apiUrl={API} onSignedOut={() => {}} />);
    await screen.findByText("C0");
    expect(
      screen.getByText("You have the maximum of 10 commutes. Delete one to add another."),
    ).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Add a commute" })).toBeNull();
  });

  it("keeps both results when actions on two commutes overlap", async () => {
    // Pause A, then pause B before A answers; A's answer arrives first. Neither may undo the
    // other on screen.
    let answerA: (v: unknown) => void = () => {};
    let answerB: (v: unknown) => void = () => {};
    call
      .mockResolvedValueOnce(LIST(MORNING, EVENING))
      .mockReturnValueOnce(new Promise((r) => (answerA = r)))
      .mockReturnValueOnce(new Promise((r) => (answerB = r)));
    render(<CommuteList apiUrl={API} onSignedOut={() => {}} />);

    fireEvent.click(await screen.findByRole("button", { name: "Pause alerts for To work" }));
    fireEvent.click(screen.getByRole("button", { name: /Pause alerts for Line 720/ }));
    answerA({ ok: true, data: { ...MORNING, active: false } });
    answerB({ ok: true, data: { ...EVENING, active: false } });

    await waitFor(() => expect(screen.getAllByText("Paused")).toHaveLength(2));
  });

  it("keeps a deletion when another commute's change answers later", async () => {
    let answerB: (v: unknown) => void = () => {};
    call
      .mockResolvedValueOnce(LIST(MORNING, EVENING))
      .mockReturnValueOnce(new Promise((r) => (answerB = r)))
      .mockResolvedValueOnce({ ok: true, data: null });
    render(<CommuteList apiUrl={API} onSignedOut={() => {}} />);

    fireEvent.click(await screen.findByRole("button", { name: /Pause alerts for Line 720/ }));
    fireEvent.click(screen.getByRole("button", { name: "Delete To work" }));
    fireEvent.click(within(item(/To work/)).getByRole("button", { name: "Yes, delete it" }));
    await waitFor(() => expect(screen.queryByText("To work")).toBeNull());
    answerB({ ok: true, data: { ...EVENING, active: false } });

    await screen.findByText("Paused");
    expect(screen.queryByText("To work")).toBeNull(); // not brought back
  });

  it("puts focus on the confirmation, and back on Delete after Keep it", async () => {
    call.mockResolvedValue(LIST(MORNING));
    render(<CommuteList apiUrl={API} onSignedOut={() => {}} />);

    fireEvent.click(await screen.findByRole("button", { name: "Delete To work" }));
    const warning = screen.getByText("Delete this commute? Its alerts stop.");
    await waitFor(() => expect(document.activeElement?.contains(warning)).toBe(true));

    fireEvent.click(screen.getByRole("button", { name: "Keep it" }));
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole("button", { name: "Delete To work" })),
    );
  });

  it("says so and takes focus when a commute turns out to be gone", async () => {
    call.mockResolvedValueOnce(LIST(MORNING)).mockResolvedValueOnce({ ok: false, status: 404 });
    render(<CommuteList apiUrl={API} onSignedOut={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: "Pause alerts for To work" }));
    const status = await screen.findByRole("status");
    expect(status.textContent).toBe("That commute was already removed.");
    await waitFor(() => expect(document.activeElement).toBe(status));
  });

  it("keeps the confirmation open when deleting fails", async () => {
    call.mockResolvedValueOnce(LIST(MORNING)).mockResolvedValueOnce({ ok: false, status: 503 });
    render(<CommuteList apiUrl={API} onSignedOut={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete To work" }));
    fireEvent.click(screen.getByRole("button", { name: "Yes, delete it" }));
    expect((await screen.findByRole("alert")).textContent).toBe(
      "That didn't work. Try again in a few minutes.",
    );
    expect(screen.getByRole("button", { name: "Yes, delete it" })).toBeTruthy();
  });

  it("hands a session lost during a change back to the account page", async () => {
    const onSignedOut = vi.fn();
    call.mockResolvedValueOnce(LIST(MORNING)).mockResolvedValueOnce({ ok: false, status: 401 });
    render(<CommuteList apiUrl={API} onSignedOut={onSignedOut} />);
    fireEvent.click(await screen.findByRole("button", { name: "Pause alerts for To work" }));
    await waitFor(() => expect(onSignedOut).toHaveBeenCalled());
  });
});
