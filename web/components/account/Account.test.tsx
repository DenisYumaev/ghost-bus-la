import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { call } = vi.hoisted(() => ({ call: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ call }));

const { Account } = await import("./Account");

const API = "https://api.example.test";
const SIGNED_IN = { ok: true, data: { email: "rider@example.org" } };

beforeEach(() => call.mockReset());

describe("Account", () => {
  it("shows which email is signed in", async () => {
    call.mockResolvedValue(SIGNED_IN);
    render(<Account apiUrl={API} />);
    expect((await screen.findByText(/Signed in as/)).textContent).toBe(
      "Signed in as rider@example.org.",
    );
    expect(call).toHaveBeenCalledWith(API, "GET", "/v1/me");
  });

  it("shows the sign-in form when there is no session", async () => {
    call.mockResolvedValue({ ok: false, status: 401 });
    render(<Account apiUrl={API} />);
    expect(await screen.findByLabelText("Email address")).toBeTruthy();
    expect(screen.queryByText(/Signed in as/)).toBeNull();
  });

  it.each([503, 0, 500])(
    "says the account is unavailable for a %i and retries on request",
    async (status) => {
      call.mockResolvedValueOnce({ ok: false, status }).mockResolvedValueOnce(SIGNED_IN);
      render(<Account apiUrl={API} />);

      expect((await screen.findByRole("alert")).textContent).toContain(
        "We couldn't load your account.",
      );
      // Not the sign-in form: the rider may well be signed in.
      expect(screen.queryByLabelText("Email address")).toBeNull();

      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      await screen.findByText(/Signed in as/);
    },
  );

  it("signs out and returns to the sign-in form", async () => {
    call.mockResolvedValueOnce(SIGNED_IN).mockResolvedValueOnce({ ok: true, data: null });
    render(<Account apiUrl={API} />);

    fireEvent.click(await screen.findByRole("button", { name: "Sign out" }));

    await screen.findByLabelText("Email address");
    expect(call).toHaveBeenLastCalledWith(API, "POST", "/v1/auth/logout");
  });

  it("stays signed in and says so when signing out fails", async () => {
    call.mockResolvedValueOnce(SIGNED_IN).mockResolvedValueOnce({ ok: false, status: 503 });
    render(<Account apiUrl={API} />);

    fireEvent.click(await screen.findByRole("button", { name: "Sign out" }));

    expect((await screen.findByRole("alert")).textContent).toBe(
      "That didn't work. Try again in a few minutes.",
    );
    expect(screen.getByText(/Signed in as/)).toBeTruthy();
  });

  it("deletes the account only after a second, explicit step", async () => {
    call.mockResolvedValueOnce(SIGNED_IN).mockResolvedValueOnce({ ok: true, data: null });
    render(<Account apiUrl={API} />);

    fireEvent.click(await screen.findByRole("button", { name: "Delete my account" }));
    expect(call).toHaveBeenCalledTimes(1); // only the GET so far
    expect(screen.getByText(/This deletes your account/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Yes, delete it" }));

    await screen.findByText("Your account has been deleted.");
    expect(call).toHaveBeenLastCalledWith(API, "DELETE", "/v1/me");
    expect(screen.queryByText(/Signed in as/)).toBeNull();
  });

  it("can back out of deleting", async () => {
    call.mockResolvedValue(SIGNED_IN);
    render(<Account apiUrl={API} />);

    fireEvent.click(await screen.findByRole("button", { name: "Delete my account" }));
    fireEvent.click(screen.getByRole("button", { name: "Keep my account" }));

    await waitFor(() => expect(screen.queryByText(/This deletes your account/)).toBeNull());
    expect(call).toHaveBeenCalledTimes(1);
  });

  it("treats a 401 on sign-out or deletion as already signed out", async () => {
    call.mockResolvedValueOnce(SIGNED_IN).mockResolvedValueOnce({ ok: false, status: 401 });
    render(<Account apiUrl={API} />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete my account" }));
    fireEvent.click(screen.getByRole("button", { name: "Yes, delete it" }));
    await screen.findByLabelText("Email address");
  });
});
