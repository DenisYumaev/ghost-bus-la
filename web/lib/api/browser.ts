/**
 * Calls made from the rider's browser to the API, carrying the session cookie (API spec
 * section 5). The public pages fetch on the server with `apiGet`; the account pages can't,
 * because the cookie is host-only on the API's host (ADR-009) and only the browser holds it.
 *
 * `apiUrl` is passed down from a server component (`apiBase()`), so the browser bundle needs no
 * build-time variable of its own.
 */
import type { paths } from "./schema";

type Method = "GET" | "POST" | "DELETE";

/** `status` is the HTTP status, or 0 when there was no usable answer (offline, not JSON). */
export type Outcome<T> = { ok: true; data: T } | { ok: false; status: number };

export async function call<T = null>(
  apiUrl: string,
  method: Method,
  path: keyof paths,
  body?: unknown,
): Promise<Outcome<T>> {
  try {
    const response = await fetch(apiUrl + path, {
      method,
      credentials: "include",
      // Always JSON: the API refuses a state-changing request with any other content type,
      // body or not, as part of its cross-site request check (API spec section 5.3).
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: "no-store",
    });
    if (!response.ok) return { ok: false, status: response.status };
    if (response.status === 204) return { ok: true, data: null as T };
    return { ok: true, data: (await response.json()) as T };
  } catch {
    return { ok: false, status: 0 };
  }
}
