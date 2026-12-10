"use client";

/**
 * The page an emailed sign-in link opens (ADR-010). The token is in the URL fragment, which
 * browsers never send to a server; this reads it, POSTs it, and removes it from the address bar.
 * Opening the link with a GET signs nobody in, so a mail scanner that follows links can't use
 * the token up.
 */
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { call } from "@/lib/api/browser";
import { t } from "@/lib/messages";

type State = "working" | "used" | "unavailable";

function tokenFromFragment(): string | null {
  return new URLSearchParams(window.location.hash.slice(1)).get("token") || null;
}

function clearFragment() {
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
}

export function VerifyLink({ apiUrl }: { apiUrl: string }) {
  const router = useRouter();
  const [state, setState] = useState<State>("working");
  // React runs an effect twice in development. The token works once, so a second POST would
  // fail and show an error over a sign-in that succeeded.
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    void (async () => {
      const token = tokenFromFragment();
      if (token === null) {
        clearFragment();
        setState("used");
        return;
      }
      const outcome = await call(apiUrl, "POST", "/v1/auth/verify", { token });
      if (outcome.ok) {
        clearFragment();
        router.replace("/account");
      } else if (outcome.status === 400 || outcome.status === 422) {
        clearFragment();
        setState("used");
      } else {
        // No verdict on the token (API down, offline): it stays, so reloading tries again.
        setState("unavailable");
      }
    })();
  }, [apiUrl, router]);

  if (state === "working") return <p role="status">{t("verify.working")}</p>;
  if (state === "unavailable") {
    return (
      <p role="alert">
        {t("verify.unavailable")}{" "}
        <button type="button" className="underline" onClick={() => window.location.reload()}>
          {t("verify.retry")}
        </button>
      </p>
    );
  }
  return (
    <p role="alert">
      {t("verify.used")}{" "}
      <Link href="/account" className="underline">
        {t("verify.newLink")}
      </Link>
    </p>
  );
}
