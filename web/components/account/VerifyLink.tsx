"use client";

/**
 * The page an emailed sign-in link opens (ADR-010). The token is in the URL fragment, which
 * browsers never send to a server. This reads it, removes it from the address bar at once, and
 * POSTs it. Opening the link with a GET signs nobody in, so a mail scanner that follows links
 * can't use the token up.
 */
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { call } from "@/lib/api/browser";
import { clearDraft, loadDraft } from "@/lib/commuteDraft";
import { t } from "@/lib/messages";

import { Announce } from "./Announce";

type Verdict = "signedIn" | "used" | "unavailable";
type State = "working" | "saving" | "used" | "unavailable";

const action = "inline-flex min-h-11 items-center underline";

function takeTokenFromFragment(): string | null {
  const token = new URLSearchParams(window.location.hash.slice(1)).get("token") || null;
  // Out of the address bar and the history entry before anything else happens.
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
  return token;
}

async function verify(apiUrl: string, token: string | null): Promise<Verdict> {
  if (token === null) return "used";
  const outcome = await call(apiUrl, "POST", "/v1/auth/verify", { token });
  if (outcome.ok) return "signedIn";
  // 400: used, expired or malformed. 422: missing or too long. Either way this link is spent.
  if (outcome.status === 400 || outcome.status === 422) return "used";
  // No verdict on the token (API down, offline, a refused origin): it may still be good.
  return "unavailable";
}

/** Where to go once signed in: a commute left by the builder is saved first (web spec
 * section 5). If the save fails, the draft stays and the builder fills itself in from it. */
async function destination(apiUrl: string): Promise<string> {
  const draft = loadDraft();
  if (draft === null) return "/account";
  const saved = await call(apiUrl, "POST", "/v1/commutes", draft);
  if (saved.ok) {
    clearDraft();
    return "/account?saved=1";
  }
  // Already saved, or never savable (at the limit): the account page shows the list either way.
  if (saved.status === 409) {
    clearDraft();
    return "/account";
  }
  return "/alerts/new";
}

export function VerifyLink({ apiUrl }: { apiUrl: string }) {
  const router = useRouter();
  const [state, setState] = useState<State>("working");
  // Kept in memory only, so "Try again" can re-send it after the fragment is gone.
  const token = useRef<string | null>(null);
  // React runs an effect twice in development. The token works once, so a second POST would
  // fail and show an error over a sign-in that succeeded.
  const started = useRef(false);

  async function afterSignIn() {
    if (loadDraft() !== null) setState("saving");
    router.replace(await destination(apiUrl));
  }

  function finish(verdict: Verdict) {
    if (verdict === "signedIn") void afterSignIn();
    else setState(verdict);
  }

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    token.current = takeTokenFromFragment();
    void verify(apiUrl, token.current).then(finish);
    // `finish` only uses the router and a state setter, both stable.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [apiUrl]);

  function retry() {
    setState("working");
    void verify(apiUrl, token.current).then(finish);
  }

  if (state === "working") return <p role="status">{t("verify.working")}</p>;
  if (state === "saving") return <p role="status">{t("verify.saving")}</p>;
  if (state === "unavailable") {
    return (
      <Announce role="alert">
        <p>{t("verify.unavailable")}</p>
        <button type="button" className={action} onClick={retry}>
          {t("verify.retry")}
        </button>
      </Announce>
    );
  }
  return (
    <Announce role="alert">
      <p>{t("verify.used")}</p>
      <Link href="/account" className={action}>
        {t("verify.newLink")}
      </Link>
    </Announce>
  );
}
