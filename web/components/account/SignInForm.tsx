"use client";

/**
 * Asks for a sign-in link (API spec section 5.1). The API answers the same way for every
 * address, so this says "if that address can receive email" and never whether an account exists.
 */
import { type FormEvent, useId, useRef, useState } from "react";

import { call } from "@/lib/api/browser";
import { type MessageKey, t } from "@/lib/messages";

import { Announce } from "./Announce";

type State = { step: "form"; error?: MessageKey } | { step: "sending" } | { step: "sent" };

export function SignInForm({
  apiUrl,
  beforeSend,
}: {
  apiUrl: string;
  /** Called before a link is requested; false sends nothing (the page shows why). */
  beforeSend?: () => boolean;
}) {
  const [email, setEmail] = useState("");
  const [state, setState] = useState<State>({ step: "form" });
  const errorId = useId();
  const field = useRef<HTMLInputElement>(null);

  /** A problem with the address: say so and put the rider back in the field. */
  function fieldError(error: MessageKey) {
    setState({ step: "form", error });
    field.current?.focus();
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    const address = email.trim();
    if (address === "") {
      fieldError("signin.error.empty");
      return;
    }
    if (beforeSend && !beforeSend()) return;
    setState({ step: "sending" });
    const outcome = await call(apiUrl, "POST", "/v1/auth/magic-link", { email: address });
    if (outcome.ok) setState({ step: "sent" });
    else if (outcome.status === 422) fieldError("signin.error.invalid");
    else setState({ step: "form", error: "signin.error.unavailable" });
  }

  if (state.step === "sent") {
    return (
      <Announce role="status" className="rounded border border-border p-3">
        <p>{t("signin.sent")}</p>
      </Announce>
    );
  }

  const error = state.step === "form" ? state.error : undefined;
  // Only a problem with the address itself marks the field; an outage isn't the rider's typo.
  const inField = error !== undefined && error !== "signin.error.unavailable";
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
          ref={field}
          aria-invalid={inField ? "true" : undefined}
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
