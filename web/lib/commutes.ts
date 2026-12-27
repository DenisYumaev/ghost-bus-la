/**
 * How a commute reads to a rider: "Weekdays, 7:15–8:00 AM". Days are 0 (Monday) to 6
 * (Sunday), as the API stores them, sorted and each once. Times are "HH:MM" at the rider's
 * stop in Los Angeles, shown as written: they are wall-clock times, never converted.
 * Words come from the message file (web spec section 9); the dash and comma are punctuation.
 */
import { t } from "@/lib/messages";

function day(d: number): string {
  return t("commute.dayNames").split(",")[d] ?? String(d);
}

export function daysLabel(days: readonly number[]): string {
  const key = days.join(",");
  if (key === "0,1,2,3,4") return t("commute.days.weekdays");
  if (key === "5,6") return t("commute.days.weekends");
  if (key === "0,1,2,3,4,5,6") return t("commute.days.everyDay");
  const run = days.length >= 3 && days.every((d, i) => i === 0 || d === (days[i - 1] ?? -2) + 1);
  if (run) return `${day(days[0] ?? 0)}–${day(days[days.length - 1] ?? 0)}`;
  return days.map(day).join(", ");
}

function clock(hhmm: string): { text: string; half: string } {
  const [h = 0, m = 0] = hhmm.split(":").map(Number);
  return {
    text: `${h % 12 === 0 ? 12 : h % 12}:${String(m).padStart(2, "0")}`,
    half: t(h < 12 ? "time.am" : "time.pm"),
  };
}

/** "7:15–8:00 AM", or "11:30 AM–12:30 PM" when the window crosses noon. */
export function windowLabel(start: string, end: string): string {
  const a = clock(start);
  const b = clock(end);
  return a.half === b.half
    ? `${a.text}–${b.text} ${b.half}`
    : `${a.text} ${a.half}–${b.text} ${b.half}`;
}
