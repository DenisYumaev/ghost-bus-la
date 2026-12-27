"use client";

/**
 * The rider's saved commutes on /account: pause, resume, delete (web spec section 3). Editing
 * days or the window, and adding one, happen in the builder (/alerts/new).
 */
import Link from "next/link";
import { useEffect, useState } from "react";

import { call } from "@/lib/api/browser";
import type { Schemas } from "@/lib/api/client";
import { daysLabel, windowLabel } from "@/lib/commutes";
import { t } from "@/lib/messages";

import { Announce } from "./Announce";

type Commute = Schemas["Commute"];
type State =
  | { step: "loading" }
  | { step: "unavailable" }
  | { step: "ready"; commutes: Commute[]; busy: string | null; confirming: string | null };
type Notice = "deleted" | "failed" | null;

const MAX = 10;
const button = "min-h-11 rounded border border-border px-3 text-sm font-medium disabled:opacity-60";

function nameOf(c: Commute): string {
  return (
    c.label ||
    t("commute.unnamed", {
      line: c.line,
      window: windowLabel(c.window_start_local, c.window_end_local),
    })
  );
}

export function CommuteList({ apiUrl, onSignedOut }: { apiUrl: string; onSignedOut: () => void }) {
  const [state, setState] = useState<State>({ step: "loading" });
  const [notice, setNotice] = useState<Notice>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let current = true;
    void call<Schemas["CommuteList"]>(apiUrl, "GET", "/v1/commutes").then((outcome) => {
      if (!current) return;
      if (outcome.ok)
        setState({ step: "ready", commutes: outcome.data.commutes, busy: null, confirming: null });
      else if (outcome.status === 401) onSignedOut();
      else setState({ step: "unavailable" });
    });
    return () => {
      current = false;
    };
  }, [apiUrl, attempt, onSignedOut]);

  if (state.step === "loading") return <p role="status">{t("loading")}</p>;
  if (state.step === "unavailable") {
    return (
      <div role="alert" className="space-y-2">
        <p>{t("commute.unavailable")}</p>
        <button
          type="button"
          className={button}
          onClick={() => {
            setState({ step: "loading" });
            setAttempt((n) => n + 1);
          }}
        >
          {t("account.retry")}
        </button>
      </div>
    );
  }

  const ready = state;
  /** A PATCH or DELETE on one commute. 404: it's already gone, so it leaves the list too. */
  async function change(c: Commute, method: "PATCH" | "DELETE") {
    setNotice(null);
    setState({ ...ready, busy: c.id });
    const body = method === "PATCH" ? { active: !c.active } : undefined;
    const outcome = await call<Commute>(apiUrl, method, "/v1/commutes/{commute_id}", body, {
      commute_id: c.id,
    });
    const others = ready.commutes.filter((x) => x.id !== c.id);
    if (outcome.ok && method === "PATCH") {
      setState({
        ...ready,
        busy: null,
        commutes: ready.commutes.map((x) => (x.id === c.id ? outcome.data : x)),
      });
    } else if (outcome.ok || outcome.status === 404) {
      setState({ ...ready, busy: null, confirming: null, commutes: others });
      if (outcome.ok) setNotice("deleted");
    } else if (outcome.status === 401) {
      onSignedOut();
    } else {
      setState({ ...ready, busy: null });
      setNotice("failed");
    }
  }

  return (
    <section className="space-y-3" aria-labelledby="commutes-heading">
      <h2 id="commutes-heading" className="text-xl font-semibold">
        {t("commute.heading")}
      </h2>
      {notice === "deleted" && (
        <Announce role="status">
          <p>{t("commute.deleted")}</p>
        </Announce>
      )}
      {notice === "failed" && <p role="alert">{t("account.failed")}</p>}
      {ready.commutes.length === 0 ? (
        <p>{t("commute.none")}</p>
      ) : (
        <ul className="space-y-3">
          {ready.commutes.map((c) => {
            const name = nameOf(c);
            const busy = ready.busy === c.id;
            return (
              <li
                key={c.id}
                aria-label={name}
                className="space-y-2 rounded border border-border p-3"
              >
                <p className="font-medium">
                  {name}
                  {!c.active && (
                    <span className="ml-2 text-sm text-muted">{t("commute.paused")}</span>
                  )}
                </p>
                <p className="text-sm">
                  {t("commute.where", { line: c.line, stop: c.stop_id })}
                  <br />
                  {daysLabel(c.days_of_week)},{" "}
                  {windowLabel(c.window_start_local, c.window_end_local)}
                </p>
                {ready.confirming === c.id ? (
                  <Announce className="flex flex-wrap items-center gap-2">
                    <p className="text-sm">{t("commute.deleteWarning")}</p>
                    <button
                      type="button"
                      className={button}
                      disabled={busy}
                      onClick={() => void change(c, "DELETE")}
                    >
                      {t("account.deleteConfirm")}
                    </button>
                    <button
                      type="button"
                      className={button}
                      disabled={busy}
                      onClick={() => setState({ ...ready, confirming: null })}
                    >
                      {t("commute.keep")}
                    </button>
                  </Announce>
                ) : (
                  <div className="flex flex-wrap gap-2">
                    <button
                      type="button"
                      className={button}
                      disabled={busy}
                      aria-label={t(c.active ? "commute.pauseFor" : "commute.resumeFor", { name })}
                      onClick={() => void change(c, "PATCH")}
                    >
                      {t(c.active ? "commute.pause" : "commute.resume")}
                    </button>
                    <button
                      type="button"
                      className={button}
                      disabled={busy}
                      aria-label={t("commute.deleteFor", { name })}
                      onClick={() => setState({ ...ready, confirming: c.id })}
                    >
                      {t("commute.delete")}
                    </button>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {ready.commutes.length >= MAX ? (
        <p className="text-sm">{t("commute.atLimit", { max: MAX })}</p>
      ) : (
        <Link href="/alerts/new" className="inline-flex min-h-11 items-center underline">
          {t("commute.add")}
        </Link>
      )}
    </section>
  );
}
