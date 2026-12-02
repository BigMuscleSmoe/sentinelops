// The flow's hostile strings (remediation/tests/hostile.py, written out as
// hostile.json; demo/tests/test_web.py keeps the two equal), and an incident
// with one of them in every text the page shows.

import raw from "./hostile.json";
import type { IncidentDetail, Metrics, TraceEvent } from "../api/contract";

type Entry = string | { repeat: string; times: number };

export const CORPUS: string[] = (raw.corpus as Entry[]).map((e) => (typeof e === "string" ? e : e.repeat.repeat(e.times)));

/** Every event kind the contract has, so each renderer gets the string. */
function extraEvents(s: string, from: number, at: string): TraceEvent[] {
  const seq = 0; // numbered below
  const events: TraceEvent[] = [
    { seq, at, kind: "said", text: s },
    { seq, at, kind: "thinking", text: s },
    { seq, at, kind: "tool_call", call: s, tool: "get_recent_logs", args: { query: s, minutes: 10, errors_only: true } },
    { seq, at, kind: "tool_result", call: s, source: s, chars: s.length, text: s, truncated: true, error: false },
    { seq, at, kind: "check", check: "patch", kept: false, detail: s },
    { seq, at, kind: "halted", by: "tool_calls" },
    { seq, at, kind: "pr_same_fix", number: 2, commented: true, title: s },
    { seq, at, kind: "pr_checks", check: s, state: "failure", poll: 1 },
    { seq, at, kind: "pr_rejected", check: s },
    { seq, at, kind: "flow_failed", error: s },
  ];
  return events.map((e, n) => ({ ...e, seq: from + n }));
}

/** The incident with s in every text field: the model's, the tools', the flow's, and the read function's own. */
export function hostileIncident(base: IncidentDetail, s: string): IncidentDetail {
  const trace = base.trace.map((e): TraceEvent => {
    switch (e.kind) {
      case "thinking":
      case "said":
        return { ...e, text: s };
      case "tool_call":
        return { ...e, args: Object.fromEntries(Object.entries(e.args).map(([k, v]) => [k, typeof v === "string" ? s : v])) };
      case "tool_result":
        return { ...e, source: s, text: s };
      case "check":
        return { ...e, detail: s };
      case "pr_checks":
        return { ...e, check: s };
      default:
        return e;
    }
  });
  const last = trace[trace.length - 1]!;
  const answer = base.answer!;
  const pr = base.pr!;
  return {
    ...base,
    summary: s,
    alarms: base.alarms.map((a) => ({ ...a, label: s })),
    trace: [...trace, ...extraEvents(s, last.seq + 1, last.at)],
    answer: {
      ...answer,
      root_cause: s,
      affected_component: s,
      running_version: s,
      runbook: { file: s, title: s },
      evidence: answer.evidence.map((e) => ({ ...e, source: s, column: s, at: s, start: s, end: s, value: s, note: s })),
      inferences: answer.inferences.map(() => ({ claim: s, rests_on: [s, s] })),
      not_checked: [s, s],
    },
    pr: {
      ...pr,
      url: s,
      title: s,
      branch: s,
      base: s,
      check: { name: s, conclusion: "failure" },
      file: s,
      release: s,
      diff: s,
      rationale: s,
    },
  };
}

export const hostileMetrics = (s: string, to: string): Metrics => ({
  period_s: 10,
  from: to,
  to,
  series: [
    { alarm: "errors", label: s, unit: "%", threshold: 5, points: [1, null, 9] },
    { alarm: "latency", label: s, unit: "ms", threshold: 1500, points: [200, 2400] },
    { alarm: "pool_wait", label: s, unit: "ms", threshold: 100, points: [null] },
  ],
});
