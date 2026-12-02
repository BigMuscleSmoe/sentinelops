// Every text on the page renders as text only (the Phase 5 plan; the user's
// addition, 2026-11-26): the flow's hostile strings, each in every text field
// the page shows, make no element or attribute the components don't make
// themselves, and each reaches the page as the characters it is.

import { afterEach, describe, expect, test } from "vitest";
import recorded from "./fixtures/incident-20261126.json";
import { CORPUS, hostileIncident, hostileMetrics } from "./hostile";
import { buttons, click, mount, type Mounted } from "./dom";
import type { Demo, IncidentDetail } from "../api/contract";
import { REPO_PR_URL } from "../api/contract";
import { RunPanel } from "../components/RunPanel";
import { Timeline } from "../components/Timeline";
import { Prose } from "../components/ui";

const RECORDED = recorded as unknown as IncidentDetail;

/** What the components make, and nothing else may appear. */
const TAGS = new Set(
  "a aside button code dd div dl dt h2 h3 li line ol p path pre rect section span strong svg time ul".split(" "),
);
const ATTRIBUTES = new Set([
  "class",
  "id",
  "href",
  "target",
  "rel",
  "type",
  "role",
  "tabindex",
  "datetime",
  "title",
  "hidden",
  "viewBox",
  "preserveAspectRatio",
  "d",
  "x",
  "y",
  "x1",
  "x2",
  "y1",
  "y2",
  "rx",
  "width",
  "height",
  "fill",
  "stroke",
  "stroke-width",
  "stroke-linecap",
  "stroke-linejoin",
  "stroke-dasharray",
  "vector-effect",
]);
/** The page's own links: its anchors, and a PR URL of the contract's exact form. */
const linkOk = (href: string) => href === "#diagnosis" || href === "#pr" || REPO_PR_URL.test(href);

const IDLE: Demo = { phase: "ready", blocked: null, retry_at: null, injected: null, today: { used: 1, limit: 20 } };

/** Text with backticks, bold marks, and newlines removed: Prose sets a backtick pair as code and a ** pair as bold, and the diff is a line per row. */
const flat = (s: string) => s.replace(/\*\*/g, "").replace(/[`\n]/g, "");

function offending(root: Element): string[] {
  const found: string[] = [];
  for (const el of root.querySelectorAll("*")) {
    const tag = el.tagName.toLowerCase();
    if (!TAGS.has(tag)) found.push(`<${tag}>`);
    for (const { name, value } of el.attributes) {
      if (!ATTRIBUTES.has(name) && !name.startsWith("aria-")) found.push(`${tag}[${name}]`);
      if (name === "href" && !linkOk(value)) found.push(`a[href=${value.slice(0, 40)}]`);
    }
  }
  return found;
}

/** Opens every disclosure, so hidden texts (tool results, evidence) render too. */
async function openAll(root: Element) {
  for (const b of root.querySelectorAll('button[aria-expanded="false"]')) await click(b);
}

let page: Mounted | null = null;
afterEach(async () => {
  await page?.unmount();
  page = null;
});

describe("the flow's hostile strings render as text", () => {
  test("the corpus is the flow's 61", () => {
    expect(CORPUS).toHaveLength(61);
  });

  test.each(CORPUS.map((s, n) => [n, s] as const))("string %i, in every field", async (_, s) => {
    const incident = hostileIncident(RECORDED, s);
    page = await mount(
      <>
        <RunPanel
          kind="latest"
          incident={incident}
          demo={IDLE}
          metrics={hostileMetrics(s, incident.opened_at)}
          done
          onReplay={() => {}}
          onBackToLive={null}
        />
        <Timeline incidents={[incident]} selected={incident.id} onSelect={() => {}} />
      </>,
    );
    await openAll(page.container);

    expect(offending(page.container)).toEqual([]);
    expect(page.container.querySelector("a[target]")).toBeNull(); // the hostile URL isn't linked
    expect(flat(page.container.textContent ?? "")).toContain(flat(s));
    // A tool's result is shown exactly as it came, character for character.
    const results = [...page.container.querySelectorAll("pre")].map((p) => p.textContent);
    expect(results).toContain(s);
  });
});

// The corpus has no ** of its own: each string again, inside bold and inside
// code, and as bold around code, as the model writes them.
test.each(CORPUS.map((s, n) => [n, s] as const))("string %i, bold and code around it", async (_, s) => {
  const text = `**${s}** then \`${s}\` then **\`${s}\`**`;
  page = await mount(
    <p>
      <Prose text={text} />
    </p>,
  );
  expect(offending(page.container)).toEqual([]);
  expect(page.container.querySelector("a")).toBeNull();
  expect(flat(page.container.textContent ?? "")).toBe(flat(text));
});

test("the recorded run renders with its one real link, the PR's", async () => {
  page = await mount(
    <RunPanel kind="latest" incident={RECORDED} demo={IDLE} metrics={null} done onReplay={() => {}} onBackToLive={null} />,
  );
  await openAll(page.container);
  expect(offending(page.container)).toEqual([]);
  const external = [...page.container.querySelectorAll("a[target]")].map((a) => a.getAttribute("href"));
  expect(external).toEqual(["https://github.com/BigMuscleSmoe/sentinelops/pull/2"]);
  expect(page.container.querySelectorAll('button[aria-expanded="false"]')).toHaveLength(0); // all opened
  expect(buttons(page.container, /Show the result/).length).toBeGreaterThan(5);
});
