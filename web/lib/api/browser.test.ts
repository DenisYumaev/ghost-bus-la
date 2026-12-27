import { afterEach, describe, expect, it, vi } from "vitest";

import { call } from "./browser";

const API = "https://api.example.test";

function answerWith(response: Response | Error) {
  const fetchMock = vi.fn<(url: string, init: RequestInit) => Promise<Response>>(async () => {
    if (response instanceof Error) throw response;
    return response;
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => vi.unstubAllGlobals());

describe("call", () => {
  it("sends JSON with the session cookie and never caches", async () => {
    const fetchMock = answerWith(new Response(null, { status: 204 }));

    const outcome = await call(API, "POST", "/v1/auth/verify", { token: "abc" });

    expect(outcome).toEqual({ ok: true, data: null });
    expect(fetchMock).toHaveBeenCalledWith(`${API}/v1/auth/verify`, {
      method: "POST",
      // The cookie lives on the API's host; without this the browser wouldn't send or keep it.
      credentials: "include",
      // The API refuses a state-changing request that isn't JSON (API spec section 5.3).
      headers: { "Content-Type": "application/json" },
      body: '{"token":"abc"}',
      cache: "no-store",
    });
  });

  it("sends the JSON content type even with no body, as logout and deletion need it", async () => {
    const fetchMock = answerWith(new Response(null, { status: 204 }));
    await call(API, "POST", "/v1/auth/logout");
    expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({
      headers: { "Content-Type": "application/json" },
      body: undefined,
    });
  });

  it("returns the body of a 200", async () => {
    answerWith(Response.json({ email: "rider@example.org" }));
    expect(await call(API, "GET", "/v1/me")).toEqual({
      ok: true,
      data: { email: "rider@example.org" },
    });
  });

  it.each([400, 401, 403, 422, 503])("reports a %i by its status and title", async (status) => {
    answerWith(Response.json({ title: "no" }, { status }));
    expect(await call(API, "GET", "/v1/me")).toEqual({ ok: false, status, title: "no" });
  });

  it("reports a refusal without a problem document by its status alone", async () => {
    answerWith(new Response("<html>bad gateway</html>", { status: 502 }));
    expect(await call(API, "GET", "/v1/me")).toEqual({ ok: false, status: 502 });
  });

  it("reports a network failure as status 0", async () => {
    answerWith(new TypeError("Failed to fetch"));
    expect(await call(API, "GET", "/v1/me")).toEqual({ ok: false, status: 0 });
  });

  it("treats a 200 that isn't JSON as a failure", async () => {
    answerWith(new Response("<html>", { status: 200 }));
    expect(await call(API, "GET", "/v1/me")).toEqual({ ok: false, status: 0 });
  });

  it("fills path parameters, encoded", async () => {
    const fetchMock = answerWith(new Response(null, { status: 204 }));
    await call(API, "DELETE", "/v1/commutes/{commute_id}", undefined, { commute_id: "a/b c" });
    expect(fetchMock.mock.calls[0]?.[0]).toBe(`${API}/v1/commutes/a%2Fb%20c`);
  });

  it("never sends a path with a parameter left unfilled", async () => {
    const fetchMock = answerWith(new Response(null, { status: 204 }));
    expect(await call(API, "DELETE", "/v1/commutes/{commute_id}")).toEqual({
      ok: false,
      status: 0,
    });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
