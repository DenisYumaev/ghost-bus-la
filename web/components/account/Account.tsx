"use client";

/**
 * The account page's content: who is signed in, sign out, delete the account; the sign-in form
 * when nobody is. Commutes and alert history join it as they are built (web spec section 3).
 * It renders in the browser because only the browser holds the session cookie (ADR-009).
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { call } from "@/lib/api/browser";
import { clearDraft } from "@/lib/commuteDraft";
import type { Schemas } from "@/lib/api/client";
import { t } from "@/lib/messages";

import { Announce } from "./Announce";
import { CommuteList } from "./CommuteList";
import { SignInForm } from "./SignInForm";

type State =
  | { step: "loading" }
  | { step: "signedOut"; notice?: "deleted" | "signedOut" }
  | { step: "unavailable" }
  | { step: "signedIn"; email: string; confirming: boolean; busy: boolean; failed: boolean };

const button = "min-h-11 rounded border border-border px-4 font-medium disabled:opacity-60";

export function Account({ apiUrl, saved = false }: { apiUrl: string; saved?: boolean }) {
  const [state, setState] = useState<State>({ step: "loading" });

  // Bumped by "Try again": the effect below asks the API again.
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    // If the component goes away or a newer attempt starts, this answer is dropped.
    let current = true;
    void call<Schemas["Me"]>(apiUrl, "GET", "/v1/me").then((outcome) => {
      if (!current) return;
      if (outcome.ok) {
        setState({
          step: "signedIn", email: outcome.data.email, confirming: false, busy: false, failed: false,
        }); // prettier-ignore
      } else if (outcome.status === 401) setState({ step: "signedOut" });
      else setState({ step: "unavailable" });
    });
    return () => {
      current = false;
    };
  }, [apiUrl, attempt]);

  // "Commute saved" is for this visit only: a reload or a bookmark mustn't say it again.
  useEffect(() => {
    if (saved) window.history.replaceState(null, "", window.location.pathname);
  }, [saved]);

  // Stable, because the commute list's effect depends on it: a new function every render
  // would fetch the list again on every render.
  const sessionLost = useCallback(() => setState({ step: "signedOut", notice: "signedOut" }), []);

  function retry() {
    setState({ step: "loading" });
    setAttempt((n) => n + 1);
  }

  // Backing out of the delete confirmation puts focus back on the button that opened it.
  const deleteButton = useRef<HTMLButtonElement>(null);
  const confirming = state.step === "signedIn" && state.confirming;
  const wasConfirming = useRef(false);
  useEffect(() => {
    if (wasConfirming.current && !confirming) deleteButton.current?.focus();
    wasConfirming.current = confirming;
  }, [confirming]);

  if (state.step === "loading") return <p role="status">{t("loading")}</p>;
  if (state.step === "unavailable") {
    return (
      <div role="alert" className="space-y-3">
        <p>{t("account.unavailable")}</p>
        <button type="button" className={button} onClick={retry}>
          {t("account.retry")}
        </button>
      </div>
    );
  }
  if (state.step === "signedOut") {
    return (
      <div className="space-y-4">
        {state.notice && (
          <Announce role="status">
            <p>{t(state.notice === "deleted" ? "account.deleted" : "account.signedOut")}</p>
          </Announce>
        )}
        <SignInForm apiUrl={apiUrl} />
      </div>
    );
  }

  const signedIn = state;
  /** Sign out or delete. A 401 means the session was already gone, which is the same result. */
  async function leave(method: "POST" | "DELETE", path: "/v1/auth/logout" | "/v1/me") {
    setState({ ...signedIn, busy: true, failed: false });
    // Leaving: an unfinished commute in this tab (lib/commuteDraft.ts) goes too.
    clearDraft();
    const outcome = await call(apiUrl, method, path);
    if (outcome.ok) {
      setState({ step: "signedOut", notice: method === "DELETE" ? "deleted" : "signedOut" });
    } else if (outcome.status === 401) setState({ step: "signedOut", notice: "signedOut" });
    else setState({ ...signedIn, busy: false, failed: true });
  }

  return (
    <div className="space-y-4">
      <p>{t("account.signedInAs", { email: state.email })}</p>
      {/* Arrived from the builder: say the commute was saved, where the rider's eyes land. */}
      {saved && (
        <Announce role="status">
          <p>{t("account.commuteSaved")}</p>
        </Announce>
      )}
      <CommuteList apiUrl={apiUrl} onSignedOut={sessionLost} />
      {state.failed && <p role="alert">{t("account.failed")}</p>}
      {state.confirming ? (
        <Announce className="space-y-3 rounded border border-border p-3">
          <p>{t("account.deleteWarning")}</p>
          <div className="flex flex-wrap gap-3">
            <button
              type="button"
              className={button}
              disabled={state.busy}
              onClick={() => void leave("DELETE", "/v1/me")}
            >
              {t("account.deleteConfirm")}
            </button>
            <button
              type="button"
              className={button}
              disabled={state.busy}
              onClick={() => setState({ ...signedIn, confirming: false, failed: false })}
            >
              {t("account.deleteCancel")}
            </button>
          </div>
        </Announce>
      ) : (
        <div className="flex flex-wrap gap-3">
          <button
            type="button"
            className={button}
            disabled={state.busy}
            onClick={() => void leave("POST", "/v1/auth/logout")}
          >
            {t("account.signOut")}
          </button>
          <button
            type="button"
            ref={deleteButton}
            className={button}
            disabled={state.busy}
            onClick={() => setState({ ...signedIn, confirming: true, failed: false })}
          >
            {t("account.delete")}
          </button>
        </div>
      )}
    </div>
  );
}
