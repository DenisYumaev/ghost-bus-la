"use client";

/**
 * The commute builder at /alerts/new (web spec section 5): a line, a direction by its
 * headsign, the boarding stop in route order, then days and a time window at that stop. The
 * rules are the API's (API spec section 4.3), checked here first so a mistake is explained in
 * the rider's words before anything is sent; the API and the table check them again.
 *
 * A signed-out rider sees the sign-in form in place of the save button, outside the builder's
 * own form (forms can't nest: the inner one's submit would also submit the outer). Requesting
 * the link first saves the commute as a draft (lib/commuteDraft.ts); the verify page saves it
 * once signed in. A draft found on arrival (the save after sign-in failed) fills the form in.
 */
import { useRouter } from "next/navigation";
import { type FormEvent, useEffect, useId, useRef, useState } from "react";

import { Announce } from "@/components/account/Announce";
import { SignInForm } from "@/components/account/SignInForm";
import { call } from "@/lib/api/browser";
import type { Schemas } from "@/lib/api/client";
import { type Draft, clearDraft, loadDraft, saveDraft } from "@/lib/commuteDraft";
import { HHMM, MAX_COMMUTES, unprintable } from "@/lib/commutes";
import { type MessageKey, t } from "@/lib/messages";

type LineChoice = { line_slug: string; display_name: string };
type Loaded<T> = { status: "idle" | "loading" | "error" } | { status: "ready"; items: T[] };
type Me = "checking" | "in" | "out" | "unknown";
/** Which control a problem is about: it gets the error's description and the focus. */
type Field = "days" | "from" | "to" | "label" | "stop" | null;
type Problem = { message: MessageKey; field: Field };

const WEEKDAYS = [0, 1, 2, 3, 4];
const MIN_MINUTES = 10;
const MAX_MINUTES = 240;
const field = "min-h-11 w-full rounded border border-border bg-transparent px-3";
const button = "min-h-11 rounded border border-border px-4 font-medium disabled:opacity-60";

function minutes(hhmm: string): number {
  const [h = 0, m = 0] = hhmm.split(":").map(Number);
  return h * 60 + m;
}

/** "HH:MM", even from a browser that adds seconds. */
function clock(value: string): string {
  return value.slice(0, 5);
}

/** The API's rules (window_problem, the label's printable check), in the rider's words. */
function check(days: Set<number>, from: string, to: string, label: string): Problem | null {
  if (days.size === 0) return { message: "builder.error.noDays", field: "days" };
  if (!HHMM.test(clock(from))) return { message: "builder.error.time", field: "from" };
  if (!HHMM.test(clock(to))) return { message: "builder.error.time", field: "to" };
  const length = minutes(clock(to)) - minutes(clock(from));
  if (length <= 0) return { message: "builder.error.order", field: "to" };
  if (length < MIN_MINUTES) return { message: "builder.error.short", field: "to" };
  if (length > MAX_MINUTES) return { message: "builder.error.long", field: "to" };
  if (unprintable(label)) return { message: "builder.error.label", field: "label" };
  return null;
}

/** A refused save. Refusals that share a status are told apart by the problem's title. */
function refusal(status: number, title: string | undefined): Problem {
  if (status === 409 && title === "Too many commutes")
    return { message: "builder.error.limit", field: null };
  if (status === 409) return { message: "builder.error.duplicate", field: null };
  if (status === 422 && title === "Not a stop on this line")
    return { message: "builder.error.stop", field: "stop" };
  if (status === 422) return { message: "builder.error.invalid", field: null };
  return { message: "builder.error.unavailable", field: null };
}

export function CommuteBuilder({
  apiUrl,
  lines,
  initialLine,
}: {
  apiUrl: string;
  lines: LineChoice[];
  initialLine?: string;
}) {
  const router = useRouter();
  const errorId = useId();
  const [me, setMe] = useState<Me>("checking");
  const [line, setLine] = useState("");
  const [directions, setDirections] = useState<Loaded<Schemas["Direction"]>>({ status: "idle" });
  const [direction, setDirection] = useState<number | null>(null);
  const [stops, setStops] = useState<Loaded<Schemas["Stop"]>>({ status: "idle" });
  const [stop, setStop] = useState("");
  const [days, setDays] = useState(new Set(WEEKDAYS));
  const [from, setFrom] = useState("07:00");
  const [to, setTo] = useState("08:00");
  const [label, setLabel] = useState("");
  // `shown` counts attempts, so the same error twice is announced twice (a new element).
  const [error, setError] = useState<(Problem & { shown: number }) | null>(null);
  const [saving, setSaving] = useState(false);
  // Each line or direction choice gets a number; an answer for an older choice is ignored.
  const latest = useRef(0);
  const controls = useRef(new Map<Exclude<Field, null>, HTMLElement | null>());
  const started = useRef(false);

  useEffect(() => {
    void call(apiUrl, "GET", "/v1/me").then((o) =>
      setMe(o.ok ? "in" : o.status === 401 ? "out" : "unknown"),
    );
  }, [apiUrl]);

  // A line chosen on its line page: load its directions as if the rider had picked it. With no
  // line given, a draft left by a save that failed after sign-in fills the form in.
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    const draft = initialLine ? null : loadDraft();
    if (draft) void restore(draft);
    else if (initialLine) void chooseLine(initialLine);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, on arrival
  }, [initialLine]);

  // The control an error is about gets focus once the error is on screen.
  useEffect(() => {
    if (error?.field) controls.current.get(error.field)?.focus();
  }, [error]);

  function fail(problem: Problem) {
    setError((e) => ({ ...problem, shown: (e?.shown ?? 0) + 1 }));
  }

  async function chooseLine(slug: string) {
    const ask = ++latest.current;
    setError(null);
    setLine(slug);
    setDirection(null);
    setStops({ status: "idle" });
    setStop("");
    if (!slug) {
      setDirections({ status: "idle" });
      return null;
    }
    setDirections({ status: "loading" });
    const o = await call<Schemas["LineDetail"]>(apiUrl, "GET", "/v1/lines/{line}", undefined, {
      line: slug,
    });
    if (ask !== latest.current) return null;
    setDirections(o.ok ? { status: "ready", items: o.data.directions } : { status: "error" });
    return o.ok ? o.data.directions : null;
  }

  async function chooseDirection(id: number, forLine = line) {
    const ask = ++latest.current;
    setError(null);
    setDirection(id);
    setStop("");
    setStops({ status: "loading" });
    const o = await call<Schemas["StopList"]>(
      apiUrl, "GET", "/v1/lines/{line}/stops", undefined, { line: forLine }, { direction_id: id },
    ); // prettier-ignore
    if (ask !== latest.current) return null;
    setStops(o.ok ? { status: "ready", items: o.data.stops } : { status: "error" });
    return o.ok ? o.data.stops : null;
  }

  /** Fill the form from a draft, loading its line's directions and stops on the way. */
  async function restore(d: Draft) {
    // A line no longer listed: nothing to restore into.
    if (!lines.some((l) => l.line_slug === d.line)) return;
    // Days, window and name don't depend on what loads next, so a failed load keeps them.
    setDays(new Set(d.days_of_week));
    setFrom(d.window_start_local);
    setTo(d.window_end_local);
    setLabel(d.label);
    const found = await chooseLine(d.line);
    if (!found?.some((x) => x.direction_id === d.direction_id)) return;
    const stopsFound = await chooseDirection(d.direction_id, d.line);
    // Only a stop the line still serves: a hidden stale value would be sent on save.
    if (stopsFound?.some((x) => x.stop_id === d.stop_id)) setStop(d.stop_id);
  }

  function toggle(day: number) {
    const next = new Set(days);
    if (next.has(day)) next.delete(day);
    else next.add(day);
    setDays(next);
  }

  /** The commute as the API takes it, or null after showing what's wrong with it. */
  function commute(): Draft | null {
    if (direction === null || !stop) {
      fail({ message: "builder.error.stopMissing", field: "stop" });
      return null;
    }
    const wrong = check(days, from, to, label.trim());
    if (wrong) {
      fail(wrong);
      return null;
    }
    setError(null);
    return {
      label: label.trim(), line, direction_id: direction, stop_id: stop,
      days_of_week: [...days].sort((a, b) => a - b),
      window_start_local: clock(from), window_end_local: clock(to),
    }; // prettier-ignore
  }

  /** Before a signed-out rider's link is sent: keep the commute for after sign-in. */
  function keepDraft(): boolean {
    const body = commute();
    if (body) saveDraft(body);
    return body !== null;
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    const body = commute();
    if (!body) return;
    setSaving(true);
    const o = await call(apiUrl, "POST", "/v1/commutes", body);
    setSaving(false);
    // Saved, already saved, or never savable (at the limit): the draft has done its job, and
    // a rider's stop and times shouldn't stay in the tab.
    if (o.ok || o.status === 409) clearDraft();
    if (o.ok) return router.push("/account?saved=1");
    if (o.status === 401) return setMe("out");
    fail(refusal(o.status, o.title));
  }

  /** The attributes that tie a control to the error about it (web spec section 6). */
  function about(name: Exclude<Field, null>) {
    const mine = error?.field === name;
    return {
      ref: (el: HTMLElement | null) => {
        controls.current.set(name, el);
      },
      "aria-invalid": mine ? ("true" as const) : undefined,
      "aria-describedby": mine ? errorId : undefined,
    };
  }

  const dayNames = t("commute.dayNames").split(",");
  const loadFailed = (retry: () => void) => (
    <div role="alert" className="space-y-2">
      <p>{t("builder.lineUnavailable")}</p>
      <button type="button" className={button} onClick={retry}>
        {t("account.retry")}
      </button>
    </div>
  );

  return (
    <>
      <form onSubmit={save} noValidate className="space-y-5">
        <div className="space-y-1">
          <label htmlFor="builder-line" className="block font-medium">
            {t("builder.line")}
          </label>
          <select
            id="builder-line"
            className={field}
            value={line}
            onChange={(e) => void chooseLine(e.target.value)}
          >
            <option value="">{t("builder.chooseLine")}</option>
            {lines.map((l) => (
              <option key={l.line_slug} value={l.line_slug}>
                {l.display_name}
              </option>
            ))}
          </select>
        </div>

        {directions.status === "loading" && <p role="status">{t("loading")}</p>}
        {directions.status === "error" && loadFailed(() => void chooseLine(line))}
        {directions.status === "ready" && (
          <fieldset className="space-y-1">
            <legend className="font-medium">{t("builder.direction")}</legend>
            {directions.items.map((d) => (
              <label key={d.direction_id} className="flex min-h-11 items-center gap-2">
                <input
                  type="radio"
                  name="direction"
                  checked={direction === d.direction_id}
                  onChange={() => void chooseDirection(d.direction_id)}
                />
                {t("builder.toward", { headsign: d.headsign })}
              </label>
            ))}
          </fieldset>
        )}

        {stops.status === "loading" && <p role="status">{t("loading")}</p>}
        {stops.status === "error" &&
          direction !== null &&
          loadFailed(() => void chooseDirection(direction))}
        {stops.status === "ready" && (
          <div className="space-y-1">
            <label htmlFor="builder-stop" className="block font-medium">
              {t("builder.stop")}
            </label>
            <select
              id="builder-stop"
              className={field}
              value={stop}
              {...about("stop")}
              onChange={(e) => {
                setError(null);
                setStop(e.target.value);
              }}
            >
              <option value="">{t("builder.chooseStop")}</option>
              {stops.items.map((s) => (
                <option key={s.stop_id} value={s.stop_id}>
                  {s.stop_name ?? t("builder.stopById", { id: s.stop_id })}
                </option>
              ))}
            </select>
          </div>
        )}

        {stop && (
          <>
            <fieldset
              className="space-y-1"
              aria-describedby={error?.field === "days" ? errorId : undefined}
            >
              <legend className="font-medium">{t("builder.days")}</legend>
              <div className="flex flex-wrap gap-3">
                {dayNames.map((name, day) => (
                  <label key={name} className="flex min-h-11 items-center gap-1">
                    <input
                      type="checkbox"
                      checked={days.has(day)}
                      // The first day carries the focus for an error about the days.
                      ref={day === 0 ? (el) => void controls.current.set("days", el) : undefined}
                      onChange={() => toggle(day)}
                    />
                    {name}
                  </label>
                ))}
              </div>
            </fieldset>
            <fieldset className="space-y-1">
              <legend className="font-medium">{t("builder.window")}</legend>
              <p className="text-sm text-muted">{t("builder.windowHelp")}</p>
              <div className="flex flex-wrap gap-3">
                <label className="space-y-1">
                  <span className="block">{t("builder.from")}</span>
                  <input
                    type="time"
                    step={60}
                    className={field}
                    value={from}
                    {...about("from")}
                    onChange={(e) => setFrom(e.target.value)}
                  />
                </label>
                <label className="space-y-1">
                  <span className="block">{t("builder.to")}</span>
                  <input
                    type="time"
                    step={60}
                    className={field}
                    value={to}
                    {...about("to")}
                    onChange={(e) => setTo(e.target.value)}
                  />
                </label>
              </div>
            </fieldset>
            <div className="space-y-1">
              <label htmlFor="builder-label" className="block font-medium">
                {t("builder.label")}
              </label>
              <input
                id="builder-label"
                maxLength={60}
                className={field}
                value={label}
                {...about("label")}
                onChange={(e) => setLabel(e.target.value)}
              />
            </div>
            {error &&
              (error.field ? (
                <p key={error.shown} id={errorId} role="alert" className="font-medium">
                  {t(error.message, { max: MAX_COMMUTES })}
                </p>
              ) : (
                // Not about one control: the message itself takes focus.
                <Announce key={error.shown} role="alert" className="font-medium">
                  <p id={errorId}>{t(error.message, { max: MAX_COMMUTES })}</p>
                </Announce>
              ))}
            {me !== "out" && (
              <button type="submit" disabled={saving || me === "checking"} className={button}>
                {saving ? t("builder.saving") : t("builder.save")}
              </button>
            )}
          </>
        )}
      </form>
      {stop && me === "out" && (
        // Outside the builder's form: forms can't nest. When a save found the session gone, this
        // replaces the button the rider just pressed, so it takes the focus.
        <Announce className="space-y-3 rounded border border-border p-3">
          <p>{t("builder.signIn")}</p>
          <SignInForm apiUrl={apiUrl} beforeSend={keepDraft} />
        </Announce>
      )}
    </>
  );
}
