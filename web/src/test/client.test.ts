// POST /api/break as OAC and the edge need it (contract.ts), and every answer
// typed: the function's four statuses as BreakAnswers, anything else unavailable.

import { afterEach, expect, test, vi } from "vitest";
import { MAX_BREAK_BODY_BYTES, type Mode } from "../api/contract";
import { asBreakAnswer, breakBody, getIncident, PAUSED, postBreak, UNAVAILABLE } from "../api/client";

afterEach(() => vi.unstubAllGlobals());

const answer = (status: number, body: unknown) =>
  vi.fn(async () => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

test("the break's body is the mode alone, under the edge's 64 bytes, hashed as sent", async () => {
  const fetch = answer(200, {
    ok: true,
    reason: "started",
    retry_at: "2026-12-02T02:38:21.602Z",
    injected: { mode: "bad_deploy", at: "2026-12-02T02:18:21.602Z", fault_ends_at: "2026-12-02T02:24:51.602Z" },
  });
  vi.stubGlobal("fetch", fetch);
  const got = await postBreak("bad_deploy");
  expect(got).toMatchObject({ ok: true, reason: "started" });

  const [url, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
  expect(url).toBe("/api/break");
  expect(init.method).toBe("POST");
  expect(init.credentials).toBe("omit");
  expect(init.body).toBe('{"mode":"bad_deploy"}');
  const headers = init.headers as Record<string, string>;
  expect(headers["Content-Type"]).toBe("application/json");
  // sha256('{"mode":"bad_deploy"}'), from Python's hashlib
  expect(headers["x-amz-content-sha256"]).toBe("8adf11e64c5fee65a00ddf58cb63477184e131593fbd7173a0efdc3c890fdd38");
  for (const mode of ["bad_deploy", "db_pool_exhaustion", "downstream_timeout"] as Mode[]) {
    expect(new TextEncoder().encode(breakBody(mode)).length).toBeLessThanOrEqual(MAX_BREAK_BODY_BYTES);
  }
});

test("a refusal comes back typed, with when it reopens", async () => {
  const body = { ok: false, reason: "cooldown", retry_at: "2026-12-02T02:38:21.602Z", injected: null };
  vi.stubGlobal("fetch", answer(429, body));
  expect(await postBreak("db_pool_exhaustion")).toEqual(body);
});

test("anything not the function's answer is unavailable; no answer at all is network", async () => {
  vi.stubGlobal("fetch", answer(400, { error: "invalid" }));
  expect(await postBreak("bad_deploy")).toEqual(UNAVAILABLE);
  vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>403</html>", { status: 403 })));
  expect(await postBreak("bad_deploy")).toEqual(UNAVAILABLE);
  vi.stubGlobal("fetch", vi.fn(async () => new Response("not json", { status: 503 })));
  expect(await postBreak("bad_deploy")).toEqual(UNAVAILABLE);
  vi.stubGlobal("fetch", answer(429, { ok: false, reason: "<script>", retry_at: null, injected: null }));
  expect(await postBreak("bad_deploy")).toEqual(UNAVAILABLE);
  vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("offline"))));
  expect(await postBreak("bad_deploy")).toBe("network");
});

test("the kill switch's throttle (reserved concurrency 0) reads as paused; any other throttle is unavailable", async () => {
  // Lambda's own body, as the site answered it live on 2026-12-02 with the switch fully on.
  const throttled = { Reason: "ReservedFunctionConcurrentInvocationLimitExceeded", Type: "User", message: "Rate Exceeded." };
  vi.stubGlobal("fetch", answer(429, throttled));
  expect(await postBreak("bad_deploy")).toEqual(PAUSED);
  expect(PAUSED).toEqual({ ok: false, reason: "paused", retry_at: null, injected: null });
  // Only as a 429: the same body under another status is off the contract.
  vi.stubGlobal("fetch", answer(503, throttled));
  expect(await postBreak("bad_deploy")).toEqual(UNAVAILABLE);
  vi.stubGlobal("fetch", answer(429, { ...throttled, Reason: "ConcurrentInvocationLimitExceeded" }));
  expect(await postBreak("bad_deploy")).toEqual(UNAVAILABLE);
});

test("an answer off the contract is refused field by field", () => {
  const ok = { ok: false, reason: "daily", retry_at: "2026-12-03T00:00:00.000Z", injected: null };
  expect(asBreakAnswer(ok)).toEqual(ok);
  expect(asBreakAnswer({ ...ok, ok: true })).toBeNull(); // ok only with started
  expect(asBreakAnswer({ ...ok, retry_at: "tomorrow" })).toBeNull();
  expect(asBreakAnswer({ ...ok, injected: { mode: "rm -rf", at: ok.retry_at, fault_ends_at: ok.retry_at } })).toBeNull();
  expect(asBreakAnswer([ok])).toBeNull();
});

test("an incident is asked for only by an ID of the contract's form", async () => {
  const fetch = answer(404, { error: "not_found" });
  vi.stubGlobal("fetch", fetch);
  expect(await getIncident("../live")).toBeNull();
  expect(await getIncident("checkout-api-20261126T183624Z")).toBeNull();
  expect(fetch.mock.calls.map((c) => (c as unknown as [string])[0])).toEqual(["/api/incidents/checkout-api-20261126T183624Z"]);
});
