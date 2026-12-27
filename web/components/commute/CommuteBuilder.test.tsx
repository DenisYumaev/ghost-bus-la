import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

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
// A draft left by one test must never fill in the next one's form.
afterEach(() => window.sessionStorage.clear());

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
    [{ from: "", to: "03:00" }, "Enter a time as hours and minutes."],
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
    // A validation 422 is about the form, not the stop.
    [
      { ok: false, status: 422, title: "Invalid parameters" },
      "Something in the form wasn't accepted. Check the times and the name, then try again.",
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

  it.each([
    ["08:00", "08:10"],
    ["07:00", "11:00"],
  ])("accepts the exact limits %s to %s, as the API does", async (start, end) => {
    api();
    await fillIn();
    fireEvent.change(screen.getByLabelText("From"), { target: { value: start } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: end } });
    save();
    await waitFor(() => expect(push).toHaveBeenCalled());
  });

  it("sends HH:MM even when the browser adds seconds", async () => {
    api();
    await fillIn();
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "07:15:00" } });
    save();
    await waitFor(() => expect(push).toHaveBeenCalled());
    expect(call.mock.calls.at(-1)?.[3]).toMatchObject({ window_start_local: "07:15" });
  });

  it("refuses a name the API would refuse, and points at the field", async () => {
    api();
    await fillIn();
    const name = screen.getByLabelText("Name (optional)");
    fireEvent.change(name, { target: { value: "To\twork" } });
    save();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toBe(
      "The name can't contain tabs, line breaks or invisible characters.",
    );
    expect(name.getAttribute("aria-invalid")).toBe("true");
    expect(name.getAttribute("aria-describedby")).toBe(alert.id);
    await waitFor(() => expect(document.activeElement).toBe(name));
  });

  it("puts focus on the time that is wrong", async () => {
    api();
    await fillIn();
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "07:05" } });
    save();
    await screen.findByRole("alert");
    await waitFor(() => expect(document.activeElement).toBe(screen.getByLabelText("To")));
  });

  it("puts focus on a refusal that isn't about one field", async () => {
    api({ "POST /v1/commutes": { ok: false, status: 503 } });
    await fillIn();
    save();
    const alert = await screen.findByRole("alert");
    await waitFor(() => expect(document.activeElement).toBe(alert));
  });

  it("forgets an old error once the rider changes the stop", async () => {
    api({ "POST /v1/commutes": { ok: false, status: 409, title: "Already saved" } });
    await fillIn();
    save();
    await screen.findByRole("alert");
    fireEvent.change(screen.getByLabelText("Boarding stop"), { target: { value: "5398" } });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  const LINE_2 = {
    ok: true,
    data: {
      ...DETAIL.data,
      line: "2",
      line_slug: "2",
      directions: [{ direction_id: 1, headsign: "Downtown" }],
    },
  };

  it("drops a slow answer for a line the rider already left", async () => {
    let answer720: (v: unknown) => void = () => {};
    call.mockImplementation(
      async (_u: string, _m: string, path: string, _b: unknown, params?: { line?: string }) => {
        if (path === "/v1/me") return SIGNED_IN;
        if (path === "/v1/lines/{line}") {
          return params?.line === "720" ? new Promise((r) => (answer720 = r)) : LINE_2;
        }
        return STOPS;
      },
    );
    render(<CommuteBuilder apiUrl={API} lines={LINES} />);
    fireEvent.change(await screen.findByLabelText("Line"), { target: { value: "720" } });
    fireEvent.change(screen.getByLabelText("Line"), { target: { value: "2" } });
    await screen.findByLabelText("Toward Downtown");
    answer720(DETAIL);
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.queryByLabelText("Toward Santa Monica")).toBeNull();
    expect(screen.getByLabelText("Toward Downtown")).toBeTruthy();
  });

  it("starts a new line with no direction chosen, and asks for that line's stops", async () => {
    api();
    await fillIn();
    call.mockImplementation(async (_u: string, _m: string, path: string) =>
      path === "/v1/lines/{line}" ? LINE_2 : path === "/v1/me" ? SIGNED_IN : STOPS,
    );
    fireEvent.change(screen.getByLabelText("Line"), { target: { value: "2" } });
    const downtown = (await screen.findByLabelText("Toward Downtown")) as HTMLInputElement;
    expect(downtown.checked).toBe(false);
    fireEvent.click(downtown);
    await screen.findByLabelText("Boarding stop");
    expect(call).toHaveBeenLastCalledWith(
      API, "GET", "/v1/lines/{line}/stops", undefined, { line: "2" }, { direction_id: 1 },
    ); // prettier-ignore
  });

  it("offers to try again when a line's directions can't load", async () => {
    api({ "GET /v1/lines/{line}": { ok: false, status: 503 } });
    render(<CommuteBuilder apiUrl={API} lines={LINES} />);
    fireEvent.change(await screen.findByLabelText("Line"), { target: { value: "720" } });
    await screen.findByRole("alert");
    api();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await screen.findByLabelText("Toward Santa Monica");
  });

  it("loads the line it was sent from once, even in StrictMode", async () => {
    api();
    render(
      <StrictMode>
        <CommuteBuilder apiUrl={API} lines={LINES} initialLine="720" />
      </StrictMode>,
    );
    await screen.findByLabelText("Toward Santa Monica");
    expect(call.mock.calls.filter((c) => c[2] === "/v1/lines/{line}")).toHaveLength(1);
  });

  describe("for a rider who isn't signed in yet", () => {
    afterEach(() => window.sessionStorage.clear());

    it("keeps the commute while the sign-in link is on its way", async () => {
      api({
        "GET /v1/me": { ok: false, status: 401 },
        "POST /v1/auth/magic-link": { ok: true, data: null },
      });
      await fillIn();
      fireEvent.change(screen.getByLabelText("Name (optional)"), { target: { value: "To work" } });
      fireEvent.change(screen.getByLabelText("Email address"), {
        target: { value: "r@example.org" },
      });
      fireEvent.click(screen.getByRole("button", { name: "Email me a sign-in link" }));
      await screen.findByText(/a sign-in link is on its way/);
      // The sign-in form is outside the builder's form: asking for a link doesn't also save.
      expect(call).not.toHaveBeenCalledWith(API, "POST", "/v1/commutes", expect.anything());
      expect(JSON.parse(window.sessionStorage.getItem("ghostbus.commuteDraft") ?? "null")).toEqual({
        label: "To work", line: "720", direction_id: 0, stop_id: "5397",
        days_of_week: [0, 1, 2, 3, 4], window_start_local: "07:00", window_end_local: "08:00",
      }); // prettier-ignore
    });

    it("sends no link while the commute itself has a problem", async () => {
      api({
        "GET /v1/me": { ok: false, status: 401 },
        "POST /v1/auth/magic-link": { ok: true, data: null },
      });
      await fillIn();
      fireEvent.change(screen.getByLabelText("To"), { target: { value: "07:05" } });
      fireEvent.change(screen.getByLabelText("Email address"), {
        target: { value: "r@example.org" },
      });
      fireEvent.click(screen.getByRole("button", { name: "Email me a sign-in link" }));
      expect((await screen.findByRole("alert")).textContent).toBe(
        "The window must be at least 10 minutes.",
      );
      expect(call).not.toHaveBeenCalledWith(API, "POST", "/v1/auth/magic-link", expect.anything());
      expect(window.sessionStorage.getItem("ghostbus.commuteDraft")).toBeNull();
    });
  });

  it("fills itself in from a commute that couldn't be saved after sign-in", async () => {
    window.sessionStorage.setItem("ghostbus.commuteDraft", JSON.stringify({
      label: "To work", line: "720", direction_id: 0, stop_id: "5397",
      days_of_week: [5, 6], window_start_local: "09:30", window_end_local: "10:00",
    })); // prettier-ignore
    api();
    render(<CommuteBuilder apiUrl={API} lines={LINES} />);
    await waitFor(() =>
      expect((screen.getByLabelText("Boarding stop") as HTMLSelectElement).value).toBe("5397"),
    );
    expect((screen.getByLabelText("Toward Santa Monica") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText("Sat") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText("Mon") as HTMLInputElement).checked).toBe(false);
    expect((screen.getByLabelText("From") as HTMLInputElement).value).toBe("09:30");
    expect((screen.getByLabelText("Name (optional)") as HTMLInputElement).value).toBe("To work");
  });

  describe("restoring a draft", () => {
    const DRAFT = {
      label: "To work", line: "720", direction_id: 0, stop_id: "5397",
      days_of_week: [5, 6], window_start_local: "09:30", window_end_local: "10:00",
    }; // prettier-ignore
    const keep = (d: object) =>
      window.sessionStorage.setItem("ghostbus.commuteDraft", JSON.stringify(d));

    it("forgets the draft once the commute is saved", async () => {
      keep(DRAFT);
      api();
      render(<CommuteBuilder apiUrl={API} lines={LINES} />);
      await waitFor(() =>
        expect((screen.getByLabelText("Boarding stop") as HTMLSelectElement).value).toBe("5397"),
      );
      save();
      await waitFor(() => expect(push).toHaveBeenCalledWith("/account?saved=1"));
      expect(window.sessionStorage.getItem("ghostbus.commuteDraft")).toBeNull();
    });

    it.each(["Already saved", "Too many commutes"])("forgets it after a 409 %s", async (title) => {
      keep(DRAFT);
      api({ "POST /v1/commutes": { ok: false, status: 409, title } });
      render(<CommuteBuilder apiUrl={API} lines={LINES} />);
      await waitFor(() =>
        expect((screen.getByLabelText("Boarding stop") as HTMLSelectElement).value).toBe("5397"),
      );
      save();
      await screen.findByRole("alert");
      expect(window.sessionStorage.getItem("ghostbus.commuteDraft")).toBeNull();
    });

    it("keeps the days, times and name when the stops fail to load, and after Try again", async () => {
      keep(DRAFT);
      api({ "GET /v1/lines/{line}/stops": { ok: false, status: 503 } });
      render(<CommuteBuilder apiUrl={API} lines={LINES} />);
      await screen.findByRole("alert");
      api();
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      await screen.findByLabelText("Boarding stop");
      fireEvent.change(screen.getByLabelText("Boarding stop"), { target: { value: "5397" } });
      expect((screen.getByLabelText("Sat") as HTMLInputElement).checked).toBe(true);
      expect((screen.getByLabelText("From") as HTMLInputElement).value).toBe("09:30");
      expect((screen.getByLabelText("Name (optional)") as HTMLInputElement).value).toBe("To work");
    });

    it("doesn't keep a stop the line no longer serves", async () => {
      keep({ ...DRAFT, stop_id: "gone" });
      api();
      render(<CommuteBuilder apiUrl={API} lines={LINES} />);
      const select = (await screen.findByLabelText("Boarding stop")) as HTMLSelectElement;
      expect(select.value).toBe("");
      expect(screen.queryByRole("button", { name: "Save commute" })).toBeNull();
    });

    it("ignores a draft for a line no longer listed", async () => {
      keep({ ...DRAFT, line: "999" });
      api();
      render(<CommuteBuilder apiUrl={API} lines={LINES} />);
      await screen.findByLabelText("Line");
      expect((screen.getByLabelText("Line") as HTMLSelectElement).value).toBe("");
      expect(call).not.toHaveBeenCalledWith(API, "GET", "/v1/lines/{line}", undefined, {
        line: "999",
      });
    });

    it("leaves the draft alone when sent from a line page", async () => {
      keep(DRAFT);
      api();
      render(<CommuteBuilder apiUrl={API} lines={LINES} initialLine="2" />);
      await screen.findByLabelText("Toward Santa Monica"); // the mock's directions, for line 2
      expect((screen.getByLabelText("Line") as HTMLSelectElement).value).toBe("2");
      expect(window.sessionStorage.getItem("ghostbus.commuteDraft")).not.toBeNull();
    });
  });
});
