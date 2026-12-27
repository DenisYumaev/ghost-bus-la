"use client";

/**
 * The rider's saved commutes on /account: pause, resume, delete (web spec section 3). Editing
 * days or the window, and adding one, happen in the builder (/alerts/new).
 *
 * Two requests on two commutes can be in flight at once, so every update is computed from the
 * newest state (`update`), never from the snapshot a click handler closed over: otherwise the
 * second answer would undo the first on screen.
 */
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { call } from "@/lib/api/browser";
import type { Schemas } from "@/lib/api/client";
import { MAX_COMMUTES as MAX, daysLabel, windowLabel } from "@/lib/commutes";
import { t } from "@/lib/messages";

import { Announce } from "./Announce";

type Commute = Schemas["Commute"];
type Ready = { step: "ready"; commutes: Commute[]; busy: string[]; confirming: string | null };
type State = { step: "loading" } | { step: "unavailable" } | Ready;
type Notice = "deleted" | "gone" | "failed" | null;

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
  // After "Keep it", focus goes back to that commute's Delete button, which replaces the
  // confirmation the rider was in.
  const refocus = useRef<string | null>(null);
  const deleteButtons = useRef(new Map<string, HTMLButtonElement>());

  useEffect(() => {
    let current = true;
    void call<Schemas["CommuteList"]>(apiUrl, "GET", "/v1/commutes").then((outcome) => {
      if (!current) return;
      if (outcome.ok) {
        setState({ step: "ready", commutes: outcome.data.commutes, busy: [], confirming: null });
      } else if (outcome.status === 401) onSignedOut();
      else setState({ step: "unavailable" });
    });
    return () => {
      current = false;
    };
  }, [apiUrl, attempt, onSignedOut]);

  useEffect(() => {
    if (refocus.current === null) return;
    deleteButtons.current.get(refocus.current)?.focus();
    refocus.current = null;
  });

  function update(next: (s: Ready) => Partial<Ready>) {
    setState((s) => (s.step === "ready" ? { ...s, ...next(s) } : s));
  }

  /** A PATCH or DELETE on one commute. 404: it's already gone, so it leaves the list too. */
  async function change(c: Commute, method: "PATCH" | "DELETE") {
    setNotice(null);
    update((s) => ({ busy: [...s.busy, c.id] }));
    const body = method === "PATCH" ? { active: !c.active } : undefined;
    const outcome = await call<Commute>(apiUrl, method, "/v1/commutes/{commute_id}", body, {
      commute_id: c.id,
    });
    const idle = (s: Ready) => s.busy.filter((id) => id !== c.id);
    if (outcome.ok && method === "PATCH") {
      update((s) => ({
        busy: idle(s),
        commutes: s.commutes.map((x) => (x.id === c.id ? outcome.data : x)),
      }));
    } else if (outcome.ok || outcome.status === 404) {
      update((s) => ({
        busy: idle(s),
        confirming: s.confirming === c.id ? null : s.confirming,
        commutes: s.commutes.filter((x) => x.id !== c.id),
      }));
      setNotice(outcome.ok ? "deleted" : "gone");
    } else if (outcome.status === 401) {
      onSignedOut();
    } else {
      update((s) => ({ busy: idle(s) }));
      setNotice("failed");
    }
  }

  function keep(c: Commute) {
    refocus.current = c.id;
    update(() => ({ confirming: null }));
  }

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

  return (
    <section className="space-y-3" aria-labelledby="commutes-heading">
      <h2 id="commutes-heading" className="text-xl font-semibold">
        {t("commute.heading")}
      </h2>
      {/* A removed commute takes its buttons with it: the news takes focus instead. */}
      {(notice === "deleted" || notice === "gone") && (
        <Announce role="status">
          <p>{t(notice === "deleted" ? "commute.deleted" : "commute.gone")}</p>
        </Announce>
      )}
      {notice === "failed" && <p role="alert">{t("account.failed")}</p>}
      {state.commutes.length === 0 ? (
        <p>{t("commute.none")}</p>
      ) : (
        <ul className="space-y-3">
          {state.commutes.map((c) => {
            const name = nameOf(c);
            const busy = state.busy.includes(c.id);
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
                  {t("commute.when", {
                    days: daysLabel(c.days_of_week),
                    window: windowLabel(c.window_start_local, c.window_end_local),
                  })}
                </p>
                {state.confirming === c.id ? (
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
                      onClick={() => keep(c)}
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
                      ref={(el) => {
                        if (el) deleteButtons.current.set(c.id, el);
                        else deleteButtons.current.delete(c.id);
                      }}
                      className={button}
                      disabled={busy}
                      aria-label={t("commute.deleteFor", { name })}
                      onClick={() => update(() => ({ confirming: c.id }))}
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
      {state.commutes.length >= MAX ? (
        <p className="text-sm">{t("commute.atLimit", { max: MAX })}</p>
      ) : (
        <Link href="/alerts/new" className="inline-flex min-h-11 items-center underline">
          {t("commute.add")}
        </Link>
      )}
    </section>
  );
}
