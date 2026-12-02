// A finished run played back shows what the live document showed at each
// moment (incidents.py's rules), on the API's own documents for two runs: the
// recorded one (a PR opened and made ready) and 2026-12-02's (no PR: upstream).

import { expect, test } from "vitest";
import recorded from "./fixtures/incident-20261126.json";
import upstream from "./fixtures/incident-20261202.json";
import type { IncidentDetail, TraceEvent } from "../api/contract";
import { ms } from "../lib/format";
import { incidentAt, replayEnd, replayStart } from "../lib/replay";

const RECORDED = recorded as unknown as IncidentDetail;
const UPSTREAM = upstream as unknown as IncidentDetail;

const when = (d: IncidentDetail, kind: TraceEvent["kind"]) => ms(d.trace.find((e) => e.kind === kind)!.at);

test("it starts at the alarm and ends a second after the flow's finish", () => {
  expect(new Date(replayStart(RECORDED)).toISOString()).toBe("2026-11-26T18:36:24.319Z");
  expect(new Date(replayEnd(RECORDED)).toISOString()).toBe("2026-11-26T18:38:32.013Z");
  expect(incidentAt(RECORDED, replayEnd(RECORDED))).toBe(RECORDED);
});

test("before its first step: the alarm, nothing else", () => {
  const shown = incidentAt(RECORDED, replayStart(RECORDED));
  expect(shown.trace).toEqual([]);
  expect(shown.alarms.map((a) => [a.label, a.ok_at])).toEqual([["Errors over 5%", null]]);
  expect([shown.status, shown.run, shown.answer, shown.pr, shown.closed_at]).toEqual(["investigating", null, null, null, null]);
  expect(shown.injected?.runbook_matches).toBeNull();
});

test("mid-run: the steps so far, still investigating", () => {
  const t = when(RECORDED, "answered") - 1;
  const shown = incidentAt(RECORDED, t);
  expect(shown.trace.length).toBeGreaterThan(10);
  expect(shown.trace.every((e) => ms(e.at) <= t)).toBe(true);
  expect([shown.status, shown.answer, shown.pr]).toEqual(["investigating", null, null]);
});

test("with the answer: the diagnosis and the run's numbers; the PR card opening", () => {
  const shown = incidentAt(RECORDED, when(RECORDED, "answered"));
  expect(shown.status).toBe("answered");
  expect(shown.answer).toBe(RECORDED.answer);
  expect(shown.run).toBe(RECORDED.run);
  expect(shown.injected?.runbook_matches).toBe(true);
  expect(shown.pr).toMatchObject({ state: "opening", number: null, diff: null, as_of: null });
});

test("the flow's events move the card: draft, CI running, then the record", () => {
  const draft = incidentAt(RECORDED, when(RECORDED, "pr_opened"));
  expect(draft.pr).toMatchObject({ state: "draft", number: 2, check: { conclusion: "pending" }, as_of: null });
  expect(draft.pr?.diff).toBe(RECORDED.pr?.diff);
  const checked = incidentAt(RECORDED, when(RECORDED, "pr_checks"));
  expect(checked.pr).toMatchObject({ state: "checks_running", check: { conclusion: "success" }, as_of: null });
  const ready = incidentAt(RECORDED, when(RECORDED, "pr_ready"));
  expect(ready.pr).toMatchObject({ state: "ready", number: 2 });
});

test("a run the gate refuses shows no PR, and why, with its answer", () => {
  expect(UPSTREAM.pr).toMatchObject({ state: "none", blockers: ["fault_elsewhere", "no_patch"] });
  const before = incidentAt(UPSTREAM, when(UPSTREAM, "answered") - 1);
  expect(before.pr).toBeNull();
  const shown = incidentAt(UPSTREAM, when(UPSTREAM, "answered"));
  expect(shown.pr).toBe(UPSTREAM.pr);
  expect(shown.injected?.mode).toBe("downstream_timeout");
});
