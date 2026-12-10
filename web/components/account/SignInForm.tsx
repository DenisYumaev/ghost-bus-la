"use client";

/**
 * Asks for a sign-in link (API spec section 5.1). The API answers the same way for every
 * address, so this says "if that address can receive email" and never whether an account exists.
 */
import { type FormEvent, useId, useState } from "react";

import { call } from "@/lib/api/browser";
import { type MessageKey, t } from "@/lib/messages";

type State = { step: "form"; error?: MessageKey } | { step: "sending" } | { step: "sent" };

export function SignInForm({ apiUrl }: { apiUrl: string }) {
  const [email, setEmail] = useState("");
  const [state, setState] = useState<State>({ step: "form" });
  const errorId = useId();

  async function submit(event: FormEvent) {
    event.preventDefault();
    const address = email.trim();
    if (address === "") {
      setState({ step: "form", error: "signin.error.empty" });
      return;
    }
    setState({ step: "sending" });
    const outcome = await call(apiUrl, "POST", "/v1/auth/magic-link", { email: address });
    if (outcome.ok) setState({ step: "sent" });
    else if (outcome.status === 422) setState({ step: "form", error: "signin.error.invalid" });
    else setState({ step: "form", error: "signin.error.unavailable" });
  }

  if (state.step === "sent") {
    return (
      <p role="status" className="rounded border border-border p-3">
        {t("signin.sent")}
      </p>
    );
  }

  const error = state.step === "form" ? state.error : undefined;
  // Only a problem with the address itself marks the field; an outage isn't the rider's typo.
  const fieldError = error !== undefined && error !== "signin.error.unavailable";
  return (
    <form onSubmit={submit} noValidate className="space-y-3">
      <p>{t("signin.intro")}</p>
      <div className="space-y-1">
        <label htmlFor="signin-email" className="block font-medium">
          {t("signin.label")}
        </label>
        <input
          id="signin-email"
          type="email"
          name="email"
          autoComplete="email"
          inputMode="email"
          value={email}
          onChange={(event) => setEmail(event.target.value)}
          aria-invalid={fieldError ? "true" : undefined}
          aria-describedby={error ? errorId : undefined}
          className="min-h-11 w-full rounded border border-border bg-transparent px-3"
        />
      </div>
      {error && (
        <p id={errorId} role="alert" className="text-sm font-medium">
          {t(error)}
        </p>
      )}
      <button
        type="submit"
        disabled={state.step === "sending"}
        className="min-h-11 rounded border border-border px-4 font-medium disabled:opacity-60"
      >
        {state.step === "sending" ? t("signin.sending") : t("signin.submit")}
      </button>
    </form>
  );
}
