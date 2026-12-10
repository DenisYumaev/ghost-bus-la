import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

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
});
