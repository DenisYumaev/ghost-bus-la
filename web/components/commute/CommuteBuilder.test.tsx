import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { call, push } = vi.hoisted(() => ({ call: vi.fn(), push: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ call }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

const { CommuteBuilder } = await import("./CommuteBuilder");

const API = "https://api.example.test";
const LINES = [
  { line_slug: "2", display_name: "2" },
  { line_slug: "720", display_name: "720" },
];
const DETAIL = {
  ok: true,
  data: {
    line: "720", line_slug: "720", display_name: "720",
    directions: [
      { direction_id: 0, headsign: "Santa Monica" },
      { direction_id: 1, headsign: "Commerce" },
    ],
  },
}; // prettier-ignore
const STOPS = {
  ok: true,
  data: {
    stops: [
      { stop_order: 1, stop_id: "5397", stop_name: "Wilshire / Western" },
      { stop_order: 2, stop_id: "5398", stop_name: null },
    ],
  },
};
const SIGNED_IN = { ok: true, data: { email: "rider@example.org" } };

/** Answers by path, like the API would. */
function api(overrides: Record<string, unknown> = {}) {
  call.mockImplementation(async (_url: string, method: string, path: string) => {
    const key = `${method} ${path}`;
    if (key in overrides) return overrides[key];
    if (key === "GET /v1/me") return SIGNED_IN;
    if (key === "GET /v1/lines/{line}") return DETAIL;
    if (key === "GET /v1/lines/{line}/stops") return STOPS;
    if (key === "POST /v1/commutes") return { ok: true, data: { id: "c1" } };
    throw new Error(`unexpected ${key}`);
  });
}

async function fillIn() {
  render(<CommuteBuilder apiUrl={API} lines={LINES} />);
  fireEvent.change(await screen.findByLabelText("Line"), { target: { value: "720" } });
  fireEvent.click(await screen.findByLabelText("Toward Santa Monica"));
  fireEvent.change(await screen.findByLabelText("Boarding stop"), { target: { value: "5397" } });
}

function save() {
  fireEvent.click(screen.getByRole("button", { name: "Save commute" }));
}

beforeEach(() => {
  call.mockReset();
  push.mockReset();
});

describe("CommuteBuilder", () => {
  it("walks from line to direction to stop, then saves and goes to the account", async () => {
    api();
    await fillIn();
    expect(call).toHaveBeenCalledWith(API, "GET", "/v1/lines/{line}", undefined, { line: "720" });
    expect(call).toHaveBeenCalledWith(
      API,
      "GET",
      "/v1/lines/{line}/stops",
      undefined,
      { line: "720" },
      { direction_id: 0 },
    );
    // Stops in route order, named; a stop without a name shows its id.
    const options = Array.from(
      (screen.getByLabelText("Boarding stop") as HTMLSelectElement).options,
    ).map((o) => o.text);
    expect(options).toEqual(["Choose a stop", "Wilshire / Western", "Stop 5398"]);

    fireEvent.change(screen.getByLabelText("Name (optional)"), { target: { value: "To work" } });
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "07:15" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "08:00" } });
    save();

    await waitFor(() => expect(push).toHaveBeenCalledWith("/account?saved=1"));
    expect(call).toHaveBeenCalledWith(API, "POST", "/v1/commutes", {
      label: "To work", line: "720", direction_id: 0, stop_id: "5397",
      days_of_week: [0, 1, 2, 3, 4], window_start_local: "07:15", window_end_local: "08:00",
    }); // prettier-ignore
  });

  it("starts on weekdays and lets the rider choose other days", async () => {
    api();
    await fillIn();
    expect((screen.getByLabelText("Mon") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText("Sat") as HTMLInputElement).checked).toBe(false);
    fireEvent.click(screen.getByLabelText("Mon"));
    fireEvent.click(screen.getByLabelText("Sat"));
    save();
    await waitFor(() => expect(push).toHaveBeenCalled());
    expect(call.mock.calls.at(-1)?.[3]).toMatchObject({ days_of_week: [1, 2, 3, 4, 5] });
  });

  it.each([
    [{ days: [] as string[] }, "Choose at least one day."],
    [{ from: "08:00", to: "08:05" }, "The window must be at least 10 minutes."],
    [{ from: "07:00", to: "11:01" }, "The window can be at most 4 hours."],
    [
      { from: "23:30", to: "00:30" },
      "The window must end after it starts. For one that crosses midnight, save two commutes.",
    ],
  ])("checks %j before sending anything", async (bad, message) => {
    api();
    await fillIn();
    for (const day of ["Mon", "Tue", "Wed", "Thu", "Fri"]) {
      if ("days" in bad) fireEvent.click(screen.getByLabelText(day));
    }
    if ("from" in bad) {
      fireEvent.change(screen.getByLabelText("From"), { target: { value: bad.from } });
      fireEvent.change(screen.getByLabelText("To"), { target: { value: bad.to } });
    }
    save();
    expect((await screen.findByRole("alert")).textContent).toBe(message);
    expect(call).not.toHaveBeenCalledWith(API, "POST", "/v1/commutes", expect.anything());
  });

  it.each([
    [
      { ok: false, status: 409, title: "Already saved" },
      "You already have a commute at this stop and time.",
    ],
    [
      { ok: false, status: 409, title: "Too many commutes" },
      "You have the maximum of 10 commutes. Delete one on your account page to add another.",
    ],
    [
      { ok: false, status: 422, title: "Not a stop on this line" },
      "That stop isn't on this line in today's schedule. Choose another.",
    ],
    [{ ok: false, status: 503 }, "We couldn't save it just now. Try again in a few minutes."],
  ])("explains a refused save (%j)", async (answer, message) => {
    api({ "POST /v1/commutes": answer });
    await fillIn();
    save();
    expect((await screen.findByRole("alert")).textContent).toBe(message);
    expect(push).not.toHaveBeenCalled();
  });

  it("asks a signed-out rider to sign in instead of saving", async () => {
    api({ "GET /v1/me": { ok: false, status: 401 } });
    await fillIn();
    expect(screen.queryByRole("button", { name: "Save commute" })).toBeNull();
    expect(screen.getByText(/Sign in to save it/)).toBeTruthy();
    expect(screen.getByLabelText("Email address")).toBeTruthy();
  });

  it("says when the line's directions or stops can't load", async () => {
    api({ "GET /v1/lines/{line}": { ok: false, status: 503 } });
    render(<CommuteBuilder apiUrl={API} lines={LINES} />);
    fireEvent.change(await screen.findByLabelText("Line"), { target: { value: "720" } });
    expect((await screen.findByRole("alert")).textContent).toContain("We couldn't load this line.");
  });

  it("forgets the direction and stop when the line changes", async () => {
    api();
    await fillIn();
    fireEvent.change(screen.getByLabelText("Line"), { target: { value: "2" } });
    await waitFor(() => expect(screen.queryByLabelText("Boarding stop")).toBeNull());
  });

  it("starts on the line it was sent from", async () => {
    api();
    render(<CommuteBuilder apiUrl={API} lines={LINES} initialLine="720" />);
    await screen.findByLabelText("Toward Santa Monica");
    expect((screen.getByLabelText("Line") as HTMLSelectElement).value).toBe("720");
    expect(call.mock.calls.filter((c) => c[2] === "/v1/lines/{line}")).toHaveLength(1);
  });
});
