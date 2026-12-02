// The page against the API's own documents (fixtures read from the deployed
// API, 2026-12-02), with fetch stubbed: what it reads and when, a refused break,
// a started one, a picked row, and a visitor's limit kept across a reload.

import { afterEach, beforeEach, expect, test, vi } from "vitest";
import recorded from "./fixtures/incident-20261126.json";
import upstream from "./fixtures/incident-20261202.json";
import listed from "./fixtures/incidents.json";
import { buttons, click, mount, settle, type Mounted } from "./dom";
import { App } from "../App";
import type { BreakAnswer, Demo, IncidentDetail, Incidents, Live } from "../api/contract";
import { FAST_MS, SLOW_MS } from "../api/live";

const RECORDED = recorded as unknown as IncidentDetail;
const UPSTREAM = upstream as unknown as IncidentDetail;
const LISTED = listed as unknown as Incidents;

const IDLE: Demo = { phase: "ready", blocked: null, retry_at: null, injected: null, today: { used: 1, limit: 20 } };
const iso = (t: number) => new Date(t).toISOString();

interface Api {
  live: Live;
  post: BreakAnswer & { status: number };
  calls: string[];
}

function stub(live: Partial<Live> = {}): Api {
  const api: Api = {
    live: { v: 1, as_of: iso(Date.now() - 5_000), demo: IDLE, incident: UPSTREAM, metrics: null, ...live },
    post: { status: 503, ok: false, reason: "unavailable", retry_at: null, injected: null },
    calls: [],
  };
  const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      api.calls.push(`${init?.method ?? "GET"} ${url}`);
      if (url === "/api/live") return json(200, api.live);
      if (url === "/api/incidents") return json(200, LISTED);
      if (url === `/api/incidents/${RECORDED.id}`) return json(200, RECORDED);
      if (url === "/api/break") {
        const { status, ...answer } = api.post;
        return json(status, answer);
      }
      return json(404, { error: "not_found" });
    }),
  );
  return api;
}

let page: Mounted | null = null;
beforeEach(() => sessionStorage.clear());
afterEach(async () => {
  await page?.unmount();
  page = null;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const text = () => page!.container.textContent ?? "";
const breakButton = () => buttons(page!.container, /Break checkout-api|Starting/)[0]!;

async function load(api: Api) {
  page = await mount(<App />);
  await settle();
  await settle();
  return api;
}

test("it shows the latest run and the timeline from the API, the button ready", async () => {
  const api = await load(stub());
  expect(api.calls).toEqual(["GET /api/live", "GET /api/incidents"]);
  expect(text()).toContain("Latest run");
  expect(text()).toContain(`incident ${UPSTREAM.id}`);
  expect(text()).toContain("Starts a real fault on the live service.");
  expect(text()).toContain("20 a day in all (1 used today).");
  expect(page!.container.querySelectorAll("aside ol > li")).toHaveLength(3);
  expect(breakButton().disabled).toBe(false);
});

test("idle, it reads /api/live every 20 s; while a run is live, every 2 s", async () => {
  const timers = vi.spyOn(window, "setTimeout");
  await load(stub());
  expect(timers.mock.calls.map((c) => c[1])).toContain(SLOW_MS);
  expect(timers.mock.calls.map((c) => c[1])).not.toContain(FAST_MS);
  await page!.unmount();

  timers.mockClear();
  await load(stub({ demo: { ...IDLE, phase: "investigating", blocked: "busy" }, incident: { ...UPSTREAM, closed_at: null, status: "investigating" } }));
  expect(timers.mock.calls.map((c) => c[1])).toContain(FAST_MS);
  expect(text()).toContain("Someone's break is running now.");
});

test("a refused break says why and when, holds the button, and plays the latest run", async () => {
  const api = await load(stub());
  const retry = Date.now() + 14 * 60_000;
  api.post = { status: 429, ok: false, reason: "cooldown", retry_at: iso(retry), injected: null };
  await click(breakButton());
  await settle();

  expect(api.calls).toContain("POST /api/break");
  const at = iso(retry).slice(11, 16);
  expect(text()).toContain(`You can start another break at ${at} UTC: one every 20 minutes per visitor.`);
  expect(breakButton().disabled).toBe(true);
  expect(text()).toContain("Replay of the run on Dec 2, 02:18 UTC");
  expect(text()).toContain("Replaying");
  // Kept for this tab, so a reload still knows it.
  expect(JSON.parse(sessionStorage.getItem("sentinelops.break")!)).toMatchObject({ reason: "cooldown" });
});

test("while the last break's alarm still fires, the line has no time and splices no word in; once quiet, the time", async () => {
  const open = { ...UPSTREAM, closed_at: null };
  await load(stub({ demo: { ...IDLE, phase: "settling", blocked: "busy", retry_at: null }, incident: open }));
  expect(text()).toContain("The last break's incident closes after 10 quiet minutes, counted once its alarms clear. The next break can start then.");
  expect(text()).not.toMatch(/then UTC|later UTC/);
  expect(breakButton().disabled).toBe(true);
  await page!.unmount();

  const closes = Date.now() + 9 * 60_000;
  await load(stub({ demo: { ...IDLE, phase: "settling", blocked: "busy", retry_at: iso(closes) }, incident: open }));
  expect(text()).toContain(`The last break's incident closes after 10 quiet minutes. The next break can start about ${iso(closes).slice(11, 16)} UTC.`);
});

test("the visitor's own break, its run over while its alarm still fires: no time yet, said as a sentence", async () => {
  const now = Date.now();
  const injected = { mode: "bad_deploy" as const, at: iso(now - 120_000), fault_ends_at: iso(now + 270_000) };
  const answer: BreakAnswer = { ok: true, reason: "started", retry_at: iso(now + 18 * 60_000), injected };
  sessionStorage.setItem("sentinelops.break", JSON.stringify(answer));
  await load(stub({ demo: { ...IDLE, phase: "settling", blocked: "busy", retry_at: null, injected }, incident: { ...UPSTREAM, closed_at: null } }));
  expect(text()).toContain("Your break's run is over. Its incident closes after 10 quiet minutes, counted once its alarms clear; the next break can start then.");
  expect(text()).not.toMatch(/then UTC|later UTC/);
});

test("the kill switch's throttle, met by a page that hadn't seen the pause yet, says paused and holds the button", async () => {
  const api = await load(stub());
  // Lambda's own 429 body: the break function at reserved concurrency 0 never ran.
  api.post = { status: 429, Reason: "ReservedFunctionConcurrentInvocationLimitExceeded", Type: "User", message: "Rate Exceeded." } as unknown as Api["post"];
  await click(breakButton());
  await settle();
  expect(api.calls).toContain("POST /api/break");
  expect(text()).toContain("Breaks are paused for now. The latest run plays below.");
  expect(text()).not.toContain("Something failed on our side");
  expect(breakButton().disabled).toBe(true);
});

test("a replay that started by itself at a limit can be stopped: Skip to the end shows the run whole (WCAG 2.2.2)", async () => {
  const api = await load(stub());
  api.post = { status: 429, ok: false, reason: "cooldown", retry_at: iso(Date.now() + 14 * 60_000), injected: null };
  await click(breakButton());
  await settle();
  expect(text()).toContain("Replaying");
  const skip = buttons(page!.container, /^Skip to the end$/)[0]!;
  expect(skip).toBeTruthy();
  await click(skip);
  await settle();
  expect(text()).toContain("Latest run");
  expect(text()).not.toContain("Replaying");
  expect(buttons(page!.container, /^Skip to the end$/)).toHaveLength(0);
  expect(buttons(page!.container, /^Replay it$/)).toHaveLength(1);
  expect(breakButton().disabled).toBe(true); // the limit still holds the button
});

test("after a reload the kept cooldown still holds the button, and the latest run plays", async () => {
  const answer: BreakAnswer = { ok: false, reason: "cooldown", retry_at: iso(Date.now() + 60_000), injected: null };
  sessionStorage.setItem("sentinelops.break", JSON.stringify(answer));
  await load(stub());
  expect(breakButton().disabled).toBe(true);
  expect(text()).toContain("Replaying");
});

test("a started break shows at once, before the edge's cached document catches up", async () => {
  const api = await load(stub());
  const now = Date.now();
  const injected = { mode: "db_pool_exhaustion" as const, at: iso(now), fault_ends_at: iso(now + 390_000) };
  api.post = { status: 200, ok: true, reason: "started", retry_at: iso(now + 20 * 60_000), injected };
  const before = api.calls.filter((c) => c === "GET /api/live").length;
  await click(breakButton());
  await settle();

  expect(text()).toContain(`Your break started at ${injected.at.slice(11, 19)} UTC. Watch it below.`);
  expect(text()).toContain("Live run");
  expect(text()).toContain("Pool exhaustion injected at");
  expect(breakButton().disabled).toBe(true);
  expect(api.calls.filter((c) => c === "GET /api/live").length).toBe(before + 1); // read again at once
});

test("picking a row loads that run; Replay plays it", async () => {
  const api = await load(stub());
  const row = buttons(page!.container, /Nov 26, 18:36 UTC/)[0]!;
  await click(row);
  await settle();
  expect(api.calls).toContain(`GET /api/incidents/${RECORDED.id}`);
  expect(text()).toContain("The run on Nov 26, 18:36 UTC");
  expect(text()).toContain("Fix PR #2");

  await click(buttons(page!.container, /^Replay it$/)[0]!);
  expect(text()).toContain("Replay of the run on Nov 26, 18:36 UTC");
  expect(text()).not.toContain("Fix PR #2"); // the PR comes when the run reaches it
});

test("an API it can't reach says so and keeps the button off", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("offline"))));
  page = await mount(<App />);
  await settle();
  expect(text()).toContain("Can't reach the demo's API right now.");
  expect(breakButton().disabled).toBe(true);
});
