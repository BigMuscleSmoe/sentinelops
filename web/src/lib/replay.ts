// Playing a finished run at its real pace, in the browser: the incident as the
// live document showed it at each moment, from its own trace. No fixture and no
// extra request: the detail the API serves holds every event's time.
//
// What's shown when mirrors the read function (demo/sentinelops_demo/
// incidents.py): the answer, the run's numbers, and the PR card appear with the
// answer; until the flow records its result the card follows the flow's trace
// events (flow_view), and its details appear once a PR number does.

import type { IncidentDetail, Pr, PrState, TraceEvent } from "../api/contract";
import { ms } from "./format";

/** A replay starts at the alarm, as a live viewer would have seen it. */
export const replayStart = (d: IncidentDetail): number => ms(d.alarms[0]?.at ?? d.opened_at);

/** It ends a second after its last event, or the flow's finish, whichever is later. */
export function replayEnd(d: IncidentDetail): number {
  const last = d.trace.length ? ms(d.trace[d.trace.length - 1]!.at) : replayStart(d);
  return Math.max(last, d.pr?.as_of ? ms(d.pr.as_of) : 0) + 1_000;
}

const NO_DETAILS = {
  number: null,
  url: null,
  title: null,
  branch: null,
  base: null,
  check: null,
  file: null,
  release: null,
  diff: null,
  additions: 0,
  deletions: 0,
  rationale: null,
  as_of: null,
} satisfies Omit<Pr, "state" | "blockers">;

/** The PR card while the flow ran: incidents.flow_view over the events seen so far. */
function prAt(final: Pr, seen: TraceEvent[]): Pr {
  if (final.state === "none") return final; // the gate's refusal is known with the answer
  let state: PrState = "opening";
  let number: number | null = null;
  let conclusion: "pending" | "success" | "failure" | null = null;
  for (const e of seen) {
    switch (e.kind) {
      case "pr_opened":
        [state, number] = ["draft", e.number];
        break;
      case "pr_same_fix":
        [state, number] = ["same_fix_open", e.number];
        break;
      case "pr_checks":
        conclusion = e.state;
        if (state !== "same_fix_open") state = e.state === "failure" ? "checks_failed" : "checks_running";
        break;
      case "pr_ready":
        number = e.number;
        if (state !== "same_fix_open") state = "ready";
        break;
      case "pr_rejected":
        state = "rejected";
        break;
      case "flow_failed":
        state = "failed";
        break;
    }
  }
  if (number === null || final.number === null) return { ...NO_DETAILS, state, blockers: [] };
  return {
    ...final,
    state,
    check: final.check && { ...final.check, conclusion: conclusion ?? "pending" },
    as_of: null,
  };
}

/** The incident as it stood at time t (ms), for a run that has finished. */
export function incidentAt(d: IncidentDetail, t: number): IncidentDetail {
  if (t >= replayEnd(d) - 1_000) return d;
  const seen = d.trace.filter((e) => ms(e.at) <= t);
  const answered = seen.some((e) => e.kind === "answered" || e.kind === "halted");
  const pr = answered && d.pr ? prAt(d.pr, seen) : null;
  return {
    ...d,
    closed_at: null,
    alarms: d.alarms
      .filter((a) => ms(a.at) <= t)
      .map((a) => ({ ...a, ok_at: a.ok_at !== null && ms(a.ok_at) <= t ? a.ok_at : null })),
    status: answered ? d.status : "investigating",
    run: answered ? d.run : null,
    injected: d.injected && { ...d.injected, runbook_matches: answered ? d.injected.runbook_matches : null },
    pr_state: pr?.state ?? "none",
    trace: seen,
    answer: answered ? d.answer : null,
    pr,
  };
}
