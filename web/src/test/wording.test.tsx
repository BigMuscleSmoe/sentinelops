// The lines a visitor reads when a time or a result isn't known yet: each a
// sentence of its own, never a fallback word spliced into one (evening 7's
// proof found "can start about then UTC" while an alarm was still firing).

import { afterEach, expect, test } from "vitest";
import recorded from "./fixtures/incident-20261126.json";
import { mount, type Mounted } from "./dom";
import type { BreakReason, Demo, IncidentDetail } from "../api/contract";
import { Pipeline } from "../components/Pipeline";
import { refusal } from "../lib/labels";

const RECORDED = recorded as unknown as IncidentDetail;
const IDLE: Demo = { phase: "ready", blocked: null, retry_at: null, injected: null, today: { used: 1, limit: 20 } };
const REASONS: BreakReason[] = ["started", "busy", "cooldown", "visitor_day", "daily", "monthly", "paused", "unavailable"];
const SPLICED = /\b(about|at) (then|later)\b|\b(then|later) UTC\b|about\s+UTC/;

let page: Mounted | null = null;
afterEach(async () => {
  await page?.unmount();
  page = null;
});

test("every refusal reads as a sentence with or without its time", () => {
  for (const reason of REASONS) {
    for (const clock of [null, "18:33"]) {
      const line = refusal(reason, clock);
      expect(line, `${reason} ${clock}`).not.toMatch(SPLICED);
      expect(line, `${reason} ${clock}`).toMatch(/[.]$/);
    }
  }
  expect(refusal("busy", "18:30")).toBe("Another break's incident is still open. The next one can start about 18:30 UTC.");
  expect(refusal("busy", null)).toBe("Another break's incident is still open. The next one can start once it closes.");
  expect(refusal("cooldown", "18:33")).toBe("You can start another break at 18:33 UTC: one every 20 minutes per visitor.");
  expect(refusal("cooldown", null)).toBe("You started a break in the last 20 minutes: one every 20 minutes per visitor.");
});

test("an unselected mode's ring is muted, not line-strong: 3:1 or more on white (WCAG 1.4.11)", async () => {
  const { BreakPanel } = await import("../components/BreakPanel");
  const viewer = { answer: null, answeredAt: 0, network: false, sending: false };
  page = await mount(<BreakPanel demo={IDLE} unreachable={false} viewer={viewer} now={Date.now()} onBreak={() => {}} />);
  const rings = [...page.container.querySelectorAll("label span[aria-hidden]")];
  expect(rings).toHaveLength(3);
  expect(rings.filter((r) => r.className.includes("border-ink"))).toHaveLength(1);
  expect(rings.filter((r) => r.className.includes("border-muted"))).toHaveLength(2);
  expect(rings.some((r) => r.className.includes("border-line-strong"))).toBe(false);
  // #6c6961 on #ffffff: 5.48:1 (index.css's tokens; line-strong #c9c6bc was 1.71:1).
  const lum = (h: string) =>
    [1, 3, 5]
      .map((i) => parseInt(h.slice(i, i + 2), 16) / 255)
      .map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
      .reduce((s, v, i) => s + v * [0.2126, 0.7152, 0.0722][i]!, 0);
  expect((1.05 / (lum("#6c6961") + 0.05)).toFixed(2)).toBe("5.48");
});

const reviewStep = async (conclusion: "pending" | "success" | "failure" | null) => {
  const pr = { ...RECORDED.pr!, state: "same_fix_open" as const, check: conclusion && { name: "test (services/checkout-api)", conclusion } };
  page = await mount(<Pipeline incident={{ ...RECORDED, pr }} demo={IDLE} />);
  const step = [...page.container.querySelectorAll("li")].find((li) => li.textContent?.includes("Ready for review"))!;
  const text = step.textContent ?? "";
  await page.unmount();
  page = null;
  return text;
};

test("a same fix's review step says what the open PR's CI shows", async () => {
  expect(await reviewStep("success")).toContain("PR #2, CI passed");
  expect(await reviewStep("success")).toContain(", done");
  expect(await reviewStep("pending")).toContain("PR #2, waiting on CI");
  expect(await reviewStep("pending")).toContain(", in progress");
  expect(await reviewStep(null)).toContain("PR #2, waiting on CI");
  expect(await reviewStep("failure")).toContain("PR #2, CI failed");
  expect(await reviewStep("failure")).toContain(", stopped");
  for (const c of ["success", "pending", "failure", null] as const) expect(await reviewStep(c)).not.toContain("already is");
});
