"use client";

/**
 * The commute builder at /alerts/new (web spec section 5): a line, a direction by its
 * headsign, the boarding stop in route order, then days and a time window at that stop. The
 * window rules are the API's (10 minutes to 4 hours, within one day), checked here first so a
 * mistake is explained before anything is sent; the API checks them again.
 *
 * A signed-out rider sees the sign-in form in place of the save button. Carrying the unfinished
 * commute through sign-in (sessionStorage, spec section 5) is the next step, not built here.
 */
import { useRouter } from "next/navigation";
import { type FormEvent, useEffect, useRef, useState } from "react";

import { SignInForm } from "@/components/account/SignInForm";
import { call } from "@/lib/api/browser";
import type { Schemas } from "@/lib/api/client";
import { type MessageKey, t } from "@/lib/messages";

type LineChoice = { line_slug: string; display_name: string };
type Loaded<T> = { status: "idle" | "loading" | "error" } | { status: "ready"; items: T[] };
type Me = "checking" | "in" | "out" | "unknown";

const WEEKDAYS = [0, 1, 2, 3, 4];
const MIN_MINUTES = 10;
const MAX_MINUTES = 240;
const field = "min-h-11 w-full rounded border border-border bg-transparent px-3";

function minutes(hhmm: string): number {
  const [h = 0, m = 0] = hhmm.split(":").map(Number);
  return h * 60 + m;
}

/** The same rules as the API and the table (API spec section 4.3), in the rider's words. */
function problem(days: Set<number>, from: string, to: string): MessageKey | null {
  if (days.size === 0) return "builder.error.noDays";
  const length = minutes(to) - minutes(from);
  if (length <= 0) return "builder.error.order";
  if (length < MIN_MINUTES) return "builder.error.short";
  if (length > MAX_MINUTES) return "builder.error.long";
  return null;
}

function refusal(status: number, title: string | undefined): MessageKey {
  if (status === 409 && title === "Too many commutes") return "builder.error.limit";
  if (status === 409) return "builder.error.duplicate";
  if (status === 422) return "builder.error.stop";
  return "builder.error.unavailable";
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
  const [error, setError] = useState<MessageKey | null>(null);
  const [saving, setSaving] = useState(false);
  // Each line or direction choice gets a number; an answer for an older choice is ignored.
  const latest = useRef(0);

  // A line chosen on its line page: load its directions as if the rider had picked it.
  const started = useRef(false);
  useEffect(() => {
    if (started.current || !initialLine) return;
    started.current = true;
    void chooseLine(initialLine);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, on arrival
  }, [initialLine]);

  useEffect(() => {
    void call(apiUrl, "GET", "/v1/me").then((o) =>
      setMe(o.ok ? "in" : o.status === 401 ? "out" : "unknown"),
    );
  }, [apiUrl]);

  async function chooseLine(slug: string) {
    const ask = ++latest.current;
    setLine(slug);
    setDirection(null);
    setStops({ status: "idle" });
    setStop("");
    if (!slug) return setDirections({ status: "idle" });
    setDirections({ status: "loading" });
    const o = await call<Schemas["LineDetail"]>(apiUrl, "GET", "/v1/lines/{line}", undefined, {
      line: slug,
    });
    if (ask !== latest.current) return;
    setDirections(o.ok ? { status: "ready", items: o.data.directions } : { status: "error" });
  }

  async function chooseDirection(id: number) {
    const ask = ++latest.current;
    setDirection(id);
    setStop("");
    setStops({ status: "loading" });
    const o = await call<Schemas["StopList"]>(
      apiUrl, "GET", "/v1/lines/{line}/stops", undefined, { line }, { direction_id: id },
    ); // prettier-ignore
    if (ask !== latest.current) return;
    setStops(o.ok ? { status: "ready", items: o.data.stops } : { status: "error" });
  }

  function toggle(day: number) {
    const next = new Set(days);
    if (next.has(day)) next.delete(day);
    else next.add(day);
    setDays(next);
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    const wrong = problem(days, from, to);
    if (wrong) return setError(wrong);
    if (direction === null || !stop) return setError("builder.error.stopMissing");
    setError(null);
    setSaving(true);
    const o = await call(apiUrl, "POST", "/v1/commutes", {
      label: label.trim(), line, direction_id: direction, stop_id: stop,
      days_of_week: [...days].sort((a, b) => a - b), window_start_local: from, window_end_local: to,
    }); // prettier-ignore
    setSaving(false);
    if (o.ok) return router.push("/account?saved=1");
    if (o.status === 401) return setMe("out");
    setError(refusal(o.status, o.title));
  }

  const dayNames = t("commute.dayNames").split(",");
  return (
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
      {directions.status === "error" && <p role="alert">{t("builder.lineUnavailable")}</p>}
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
      {stops.status === "error" && <p role="alert">{t("builder.lineUnavailable")}</p>}
      {stops.status === "ready" && (
        <div className="space-y-1">
          <label htmlFor="builder-stop" className="block font-medium">
            {t("builder.stop")}
          </label>
          <select
            id="builder-stop"
            className={field}
            value={stop}
            onChange={(e) => setStop(e.target.value)}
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
          <fieldset className="space-y-1">
            <legend className="font-medium">{t("builder.days")}</legend>
            <div className="flex flex-wrap gap-3">
              {dayNames.map((name, day) => (
                <label key={name} className="flex min-h-11 items-center gap-1">
                  <input type="checkbox" checked={days.has(day)} onChange={() => toggle(day)} />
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
              onChange={(e) => setLabel(e.target.value)}
            />
          </div>
          {error && (
            <p role="alert" className="font-medium">
              {t(error, { max: 10 })}
            </p>
          )}
          {me === "out" ? (
            <div className="space-y-3 rounded border border-border p-3">
              <p>{t("builder.signIn")}</p>
              <SignInForm apiUrl={apiUrl} />
            </div>
          ) : (
            <button
              type="submit"
              disabled={saving || me === "checking"}
              className="min-h-11 rounded border border-border px-4 font-medium disabled:opacity-60"
            >
              {saving ? t("builder.saving") : t("builder.save")}
            </button>
          )}
        </>
      )}
    </form>
  );
}
