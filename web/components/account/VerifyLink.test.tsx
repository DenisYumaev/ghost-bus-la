import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { call, replace } = vi.hoisted(() => ({ call: vi.fn(), replace: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ call }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace }) }));

const { VerifyLink } = await import("./VerifyLink");

const API = "https://api.example.test";
const TOKEN = "t0ken-from-the-email";

function open(hash: string) {
  window.history.replaceState(null, "", `/auth/verify${hash}`);
}

beforeEach(() => {
  call.mockReset();
  replace.mockReset();
});

describe("VerifyLink", () => {
  it("posts the token from the fragment, clears it, and goes to the account page", async () => {
    call.mockResolvedValue({ ok: true, data: null });
    open(`#token=${TOKEN}`);

    render(<VerifyLink apiUrl={API} />);

    await waitFor(() => expect(replace).toHaveBeenCalledWith("/account"));
    expect(call).toHaveBeenCalledWith(API, "POST", "/v1/auth/verify", { token: TOKEN });
    // The token is single use, but it shouldn't sit in the address bar or the history.
    expect(window.location.hash).toBe("");
    expect(window.location.pathname).toBe("/auth/verify");
  });

  it("posts once even when React runs the effect twice", async () => {
    call.mockResolvedValue({ ok: true, data: null });
    open(`#token=${TOKEN}`);

    render(
      <StrictMode>
        <VerifyLink apiUrl={API} />
      </StrictMode>,
    );

    await waitFor(() => expect(replace).toHaveBeenCalled());
    // A second POST would find the token already used and show an error over a good sign-in.
    expect(call).toHaveBeenCalledTimes(1);
  });

  it.each([400, 422])(
    "says the link is used or expired for a %i and offers a new one",
    async (status) => {
      call.mockResolvedValue({ ok: false, status });
      open(`#token=${TOKEN}`);

      render(<VerifyLink apiUrl={API} />);

      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toContain("This sign-in link has expired or was already used.");
      expect(screen.getByRole("link", { name: "Get a new link" }).getAttribute("href")).toBe(
        "/account",
      );
      expect(window.location.hash).toBe("");
      expect(replace).not.toHaveBeenCalled();
    },
  );

  it.each(["", "#", "#token=", "#other=1"])("treats %j as a link with no token", async (hash) => {
    open(hash);
    render(<VerifyLink apiUrl={API} />);
    await screen.findByRole("alert");
    expect(call).not.toHaveBeenCalled();
  });

  it("takes the token out of the address bar before the API has answered", async () => {
    // ADR-010: cleared once read. The request can take seconds; the token must not sit in the
    // URL for that long, or be left in the history if the rider navigates away.
    let finish: (value: unknown) => void = () => {};
    call.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    open(`#token=${TOKEN}`);

    render(<VerifyLink apiUrl={API} />);

    await waitFor(() => expect(call).toHaveBeenCalled());
    expect(window.location.hash).toBe("");
    finish({ ok: true, data: null });
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/account"));
  });

  it.each([503, 0, 500, 403])(
    "gives no verdict on the link for a %i, and Try again re-sends the same token",
    async (status) => {
      call
        .mockResolvedValueOnce({ ok: false, status })
        .mockResolvedValueOnce({ ok: true, data: null });
      open(`#token=${TOKEN}`);

      render(<VerifyLink apiUrl={API} />);

      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toContain("Your link may still work.");
      expect(window.location.hash).toBe(""); // the token is held in memory, not in the URL

      fireEvent.click(screen.getByRole("button", { name: "Try again" }));

      await waitFor(() => expect(replace).toHaveBeenCalledWith("/account"));
      expect(call).toHaveBeenCalledTimes(2);
      expect(call).toHaveBeenLastCalledWith(API, "POST", "/v1/auth/verify", { token: TOKEN });
    },
  );

  it("moves focus to the message when the link can't be used", async () => {
    call.mockResolvedValue({ ok: false, status: 400 });
    open(`#token=${TOKEN}`);
    render(<VerifyLink apiUrl={API} />);
    const alert = await screen.findByRole("alert");
    await waitFor(() => expect(document.activeElement).toBe(alert));
  });

  it("never renders the token", async () => {
    call.mockResolvedValue({ ok: false, status: 400 });
    open(`#token=${TOKEN}`);
    const { container } = render(<VerifyLink apiUrl={API} />);
    await screen.findByRole("alert");
    expect(container.innerHTML).not.toContain(TOKEN);
  });

  describe("with a commute waiting from the builder", () => {
    const DRAFT = {
      label: "", line: "720", direction_id: 0, stop_id: "5397", days_of_week: [0],
      window_start_local: "07:15", window_end_local: "08:00",
    }; // prettier-ignore

    beforeEach(() => window.sessionStorage.setItem("ghostbus.commuteDraft", JSON.stringify(DRAFT)));
    afterEach(() => window.sessionStorage.clear());

    function answers(save: unknown) {
      call.mockImplementation(async (_u: string, _m: string, path: string) =>
        path === "/v1/commutes" ? save : { ok: true, data: null },
      );
    }

    it("saves it once signed in, forgets it, and shows the account", async () => {
      answers({ ok: true, data: { id: "c1" } });
      open(`#token=${TOKEN}`);
      render(<VerifyLink apiUrl={API} />);
      await waitFor(() => expect(replace).toHaveBeenCalledWith("/account?saved=1"));
      expect(call).toHaveBeenCalledWith(API, "POST", "/v1/commutes", DRAFT);
      expect(window.sessionStorage.getItem("ghostbus.commuteDraft")).toBeNull();
    });

    it.each(["Already saved", "Too many commutes"])(
      "forgets it and shows the account after a 409 %s",
      async (title) => {
        answers({ ok: false, status: 409, title });
        open(`#token=${TOKEN}`);
        render(<VerifyLink apiUrl={API} />);
        await waitFor(() => expect(replace).toHaveBeenCalledWith("/account"));
        expect(window.sessionStorage.getItem("ghostbus.commuteDraft")).toBeNull();
      },
    );

    it.each([
      { ok: false, status: 503 },
      { ok: false, status: 0 },
      { ok: false, status: 401 },
      { ok: false, status: 422, title: "Not a stop on this line" },
      { ok: false, status: 422, title: "Invalid parameters" },
    ])("keeps it and returns to the builder when the save fails (%j)", async (answer) => {
      answers(answer);
      open(`#token=${TOKEN}`);
      render(<VerifyLink apiUrl={API} />);
      await waitFor(() => expect(replace).toHaveBeenCalledWith("/alerts/new"));
      expect(window.sessionStorage.getItem("ghostbus.commuteDraft")).not.toBeNull();
    });

    it("says it is saving the commute while it does", async () => {
      let finish: (v: unknown) => void = () => {};
      call.mockImplementation(async (_u: string, _m: string, path: string) =>
        path === "/v1/commutes" ? new Promise((r) => (finish = r)) : { ok: true, data: null },
      );
      open(`#token=${TOKEN}`);
      render(<VerifyLink apiUrl={API} />);
      expect((await screen.findByRole("status")).textContent).toBe(
        "Signed in. Saving your commute…",
      );
      finish({ ok: true, data: { id: "c1" } });
      await waitFor(() => expect(replace).toHaveBeenCalledWith("/account?saved=1"));
    });

    it("posts the commute once, after a retried sign-in and in StrictMode", async () => {
      let first = true;
      call.mockImplementation(async (_u: string, _m: string, path: string) => {
        if (path === "/v1/auth/verify" && first) {
          first = false;
          return { ok: false, status: 503 };
        }
        return path === "/v1/commutes"
          ? { ok: true, data: { id: "c1" } }
          : { ok: true, data: null };
      });
      open(`#token=${TOKEN}`);
      render(
        <StrictMode>
          <VerifyLink apiUrl={API} />
        </StrictMode>,
      );
      fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
      await waitFor(() => expect(replace).toHaveBeenCalledWith("/account?saved=1"));
      expect(call.mock.calls.filter((c) => c[2] === "/v1/commutes")).toHaveLength(1);
    });
  });
});
