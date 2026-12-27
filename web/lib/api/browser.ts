/**
 * Calls made from the rider's browser to the API, carrying the session cookie (API spec
 * section 5). The public pages fetch on the server with `apiGet`; the account pages can't,
 * because the cookie is host-only on the API's host (ADR-009) and only the browser holds it.
 *
 * `apiUrl` is passed down from a server component (`apiBase()`), so the browser bundle needs no
 * build-time variable of its own.
 */
import { buildPath, buildQuery } from "./client";
import type { paths } from "./schema";

type Method = "GET" | "POST" | "PATCH" | "DELETE";

/** `status` is the HTTP status, or 0 when there was no usable answer (offline, not JSON).
 * `title` is the problem document's title when the API sent one (API spec section 2): it tells
 * apart refusals that share a status, such as the two 409s for a commute. */
export type Outcome<T> = { ok: true; data: T } | { ok: false; status: number; title?: string };

async function problemTitle(response: Response): Promise<string | undefined> {
  const body: unknown = await response.json().catch(() => null);
  return body !== null &&
    typeof body === "object" &&
    "title" in body &&
    typeof body.title === "string"
    ? body.title
    : undefined;
}

export async function call<T = null>(
  apiUrl: string,
  method: Method,
  path: keyof paths,
  body?: unknown,
  params?: Record<string, string>,
  query?: Record<string, string | number>,
): Promise<Outcome<T>> {
  try {
    // buildPath throws for a missing or dot-only parameter: reported like any failure, and
    // nothing is sent.
    const response = await fetch(apiUrl + buildPath(path, params) + buildQuery(query), {
      method,
      credentials: "include",
      // Always JSON: the API refuses a state-changing request with any other content type,
      // body or not, as part of its cross-site request check (API spec section 5.3).
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: "no-store",
    });
    if (!response.ok) {
      const title = await problemTitle(response);
      return title === undefined
        ? { ok: false, status: response.status }
        : { ok: false, status: response.status, title };
    }
    if (response.status === 204) return { ok: true, data: null as T };
    return { ok: true, data: (await response.json()) as T };
  } catch {
    return { ok: false, status: 0 };
  }
}
