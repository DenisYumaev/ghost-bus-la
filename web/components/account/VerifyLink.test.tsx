import { render, screen, waitFor } from "@testing-library/react";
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

  it.each([503, 0, 500])(
    "keeps the token when the API can't be reached (%i), so a reload retries",
    async (status) => {
      call.mockResolvedValue({ ok: false, status });
      open(`#token=${TOKEN}`);

      render(<VerifyLink apiUrl={API} />);

      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toContain("We couldn't sign you in just now.");
      expect(window.location.hash).toBe(`#token=${TOKEN}`);
    },
  );

  it("never renders the token", async () => {
    call.mockResolvedValue({ ok: false, status: 400 });
    open(`#token=${TOKEN}`);
    const { container } = render(<VerifyLink apiUrl={API} />);
    await screen.findByRole("alert");
    expect(container.innerHTML).not.toContain(TOKEN);
  });
});
