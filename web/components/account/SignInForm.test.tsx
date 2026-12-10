import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { call } = vi.hoisted(() => ({ call: vi.fn() }));
vi.mock("@/lib/api/browser", () => ({ call }));

const { SignInForm } = await import("./SignInForm");

const API = "https://api.example.test";

function submit(email: string) {
  fireEvent.change(screen.getByLabelText("Email address"), { target: { value: email } });
  fireEvent.click(screen.getByRole("button", { name: "Email me a sign-in link" }));
}

beforeEach(() => call.mockReset());

describe("SignInForm", () => {
  it("asks the API for a link and says what happens next, the same for every address", async () => {
    call.mockResolvedValue({ ok: true, data: { detail: "ignored" } });
    render(<SignInForm apiUrl={API} />);

    submit("  rider@example.org ");

    await screen.findByText(/If that address can receive email, a sign-in link is on its way/);
    expect(call).toHaveBeenCalledWith(API, "POST", "/v1/auth/magic-link", {
      email: "rider@example.org",
    });
    // The form is gone: a second click can't use up the hourly limit.
    expect(screen.queryByRole("button", { name: "Email me a sign-in link" })).toBeNull();
    expect(screen.getByRole("status").textContent).toContain("15 minutes");
  });

  it("does not call the API for an empty address", () => {
    render(<SignInForm apiUrl={API} />);
    submit("   ");
    expect(call).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toBe("Enter your email address.");
  });

  it("ties a rejected address to the field", async () => {
    call.mockResolvedValue({ ok: false, status: 422 });
    render(<SignInForm apiUrl={API} />);

    submit("not-an-email");

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toBe("That doesn't look like an email address.");
    const field = screen.getByLabelText("Email address");
    expect(field.getAttribute("aria-invalid")).toBe("true");
    expect(field.getAttribute("aria-describedby")).toBe(alert.id);
  });

  it.each([
    [503, "Sign-in isn't available right now. Try again in a few minutes."],
    [0, "Sign-in isn't available right now. Try again in a few minutes."],
    [500, "Sign-in isn't available right now. Try again in a few minutes."],
  ])("says sign-in is unavailable for a %i and lets the rider retry", async (status, text) => {
    call.mockResolvedValue({ ok: false, status });
    render(<SignInForm apiUrl={API} />);

    submit("rider@example.org");

    expect((await screen.findByRole("alert")).textContent).toBe(text);
    expect(screen.getByRole("button", { name: "Email me a sign-in link" })).toBeTruthy();
  });

  it("disables the button while the request is in flight", async () => {
    let finish: (value: unknown) => void = () => {};
    call.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    render(<SignInForm apiUrl={API} />);

    submit("rider@example.org");

    const button = screen.getByRole("button") as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    finish({ ok: true, data: null });
    await waitFor(() => expect(screen.getByRole("status")).toBeTruthy());
  });
});
