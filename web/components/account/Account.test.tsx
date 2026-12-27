import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { call } = vi.hoisted(() => ({ call: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ call }));

// The list has its own tests; here it only has to appear, and to hand back a lost session.
const { commuteList } = vi.hoisted(() => ({ commuteList: vi.fn() }));
vi.mock("./CommuteList", () => ({
  CommuteList: (props: { apiUrl: string; onSignedOut: () => void }) => {
    commuteList(props);
    return <button onClick={props.onSignedOut}>stub: session lost</button>;
  },
}));

const { Account } = await import("./Account");

const API = "https://api.example.test";
const SIGNED_IN = { ok: true, data: { email: "rider@example.org" } };

beforeEach(() => {
  call.mockReset();
  commuteList.mockReset();
});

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
    const notice = screen.getByRole("status");
    expect(notice.textContent).toBe("You're signed out.");
    await waitFor(() => expect(document.activeElement).toBe(notice));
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
    const warning = screen.getByText(/This deletes your account/);
    // The button that was focused is gone: focus moves to the warning, so it is read out.
    await waitFor(() => expect(document.activeElement?.contains(warning)).toBe(true));

    fireEvent.click(screen.getByRole("button", { name: "Yes, delete it" }));

    const notice = await screen.findByRole("status");
    expect(notice.textContent).toBe("Your account has been deleted.");
    await waitFor(() => expect(document.activeElement).toBe(notice));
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
    await waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByRole("button", { name: "Delete my account" }),
      ),
    );
  });

  it("treats a 401 on deletion as already signed out, and doesn't claim a deletion", async () => {
    call.mockResolvedValueOnce(SIGNED_IN).mockResolvedValueOnce({ ok: false, status: 401 });
    render(<Account apiUrl={API} />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete my account" }));
    fireEvent.click(screen.getByRole("button", { name: "Yes, delete it" }));
    await screen.findByLabelText("Email address");
    expect(screen.getByRole("status").textContent).toBe("You're signed out.");
    expect(screen.queryByText("Your account has been deleted.")).toBeNull();
  });

  it.each([503, 403, 0])("keeps the confirmation open when deleting fails (%i)", async (status) => {
    call.mockResolvedValueOnce(SIGNED_IN).mockResolvedValueOnce({ ok: false, status });
    render(<Account apiUrl={API} />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete my account" }));
    fireEvent.click(screen.getByRole("button", { name: "Yes, delete it" }));

    expect((await screen.findByRole("alert")).textContent).toBe(
      "That didn't work. Try again in a few minutes.",
    );
    expect(screen.getByRole("button", { name: "Yes, delete it" })).toBeTruthy();
    expect(screen.getByText(/Signed in as/)).toBeTruthy();
  });

  it("disables both buttons while a request is in flight, so a double tap sends one", async () => {
    let finish: (value: unknown) => void = () => {};
    call.mockResolvedValueOnce(SIGNED_IN).mockReturnValueOnce(new Promise((r) => (finish = r)));
    render(<Account apiUrl={API} />);

    const signOut = (await screen.findByRole("button", { name: "Sign out" })) as HTMLButtonElement;
    fireEvent.click(signOut);
    fireEvent.click(signOut);

    expect(signOut.disabled).toBe(true);
    expect(
      (screen.getByRole("button", { name: "Delete my account" }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(call).toHaveBeenCalledTimes(2); // the GET and one POST
    finish({ ok: true, data: null });
    await screen.findByLabelText("Email address");
  });

  it("doesn't take focus when the page simply loads signed out", async () => {
    call.mockResolvedValue({ ok: false, status: 401 });
    render(<Account apiUrl={API} />);
    await screen.findByLabelText("Email address");
    expect(screen.queryByRole("status")).toBeNull();
    expect(document.activeElement).toBe(document.body);
  });

  it("shows the rider's commutes once signed in, with the same callback every render", async () => {
    call.mockResolvedValue(SIGNED_IN);
    render(<Account apiUrl={API} />);
    await screen.findByText(/Signed in as/);
    expect(commuteList).toHaveBeenCalledWith(expect.objectContaining({ apiUrl: API }));
    const callbacks = new Set(commuteList.mock.calls.map(([props]) => props.onSignedOut));
    expect(callbacks.size).toBe(1);
  });

  it("goes back to the sign-in form when the list finds the session gone", async () => {
    call.mockResolvedValue(SIGNED_IN);
    render(<Account apiUrl={API} />);
    fireEvent.click(await screen.findByRole("button", { name: "stub: session lost" }));
    await screen.findByLabelText("Email address");
  });

  it("confirms a commute saved by the builder", async () => {
    call.mockResolvedValue(SIGNED_IN);
    window.history.replaceState(null, "", "/account?saved=1");
    render(<Account apiUrl={API} saved />);
    const status = await screen.findByText(/Commute saved/);
    expect(status.closest("[role=status]")).toBeTruthy();
    expect(window.location.search).toBe(""); // not shown again on reload
  });

  it("says nothing about saving on a plain visit", async () => {
    call.mockResolvedValue(SIGNED_IN);
    render(<Account apiUrl={API} />);
    await screen.findByText(/Signed in as/);
    expect(screen.queryByText(/Commute saved/)).toBeNull();
  });

  it("forgets an unfinished commute when the rider signs out", async () => {
    window.sessionStorage.setItem("ghostbus.commuteDraft", "{}");
    call.mockResolvedValueOnce(SIGNED_IN).mockResolvedValueOnce({ ok: true, data: null });
    render(<Account apiUrl={API} />);
    fireEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    await screen.findByLabelText("Email address");
    expect(window.sessionStorage.getItem("ghostbus.commuteDraft")).toBeNull();
  });
});
