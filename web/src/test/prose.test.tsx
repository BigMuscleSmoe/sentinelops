// How the model's text is split: backtick pairs as code, ** pairs as bold,
// by splitting strings only. The agent's last step in the 12-02 run is the
// real case: eight bold pairs, code, and list lines.

import { afterEach, describe, expect, test } from "vitest";
import upstream from "./fixtures/incident-20261202.json";
import recorded from "./fixtures/incident-20261126.json";
import { buttons, click, mount, type Mounted } from "./dom";
import type { IncidentDetail } from "../api/contract";
import { ClampedProse, prosePieces, Prose } from "../components/ui";
import { RunPanel } from "../components/RunPanel";

const UPSTREAM = upstream as unknown as IncidentDetail;
const RECORDED = recorded as unknown as IncidentDetail;

/** The pieces as [text, "c" for code, "b" for bold] for short comparisons. */
const shape = (text: string) => prosePieces(text).map((p) => [p.text, (p.code ? "c" : "") + (p.bold ? "b" : "")]);

describe("prosePieces", () => {
  test("plain text is one piece", () => {
    expect(shape("No deploy landed.")).toEqual([["No deploy landed.", ""]]);
  });
  test("a backtick pair is code; an unpaired backtick leaves the text as written", () => {
    expect(shape("in `apply_promo` here")).toEqual([["in ", ""], ["apply_promo", "c"], [" here", ""]]);
    expect(shape("a ` b")).toEqual([["a ` b", ""]]);
  });
  test("a ** pair is bold", () => {
    expect(shape("**Payments.** It rose.")).toEqual([["Payments.", "b"], [" It rose.", ""]]);
  });
  test("bold around code, and code inside a bold run", () => {
    expect(shape("**`pricing.py`** fixed")).toEqual([["pricing.py", "cb"], [" fixed", ""]]);
    expect(shape("**the `db` pool**")).toEqual([["the ", "b"], ["db", "cb"], [" pool", "b"]]);
  });
  test("** inside code stays as written", () => {
    expect(shape("`**not bold**`")).toEqual([["**not bold**", "c"]]);
  });
  test("a ** that can't open or close stays as written", () => {
    expect(shape("2 ** 10 and 3 ** 2")).toEqual([["2 ** 10 and 3 ** 2", ""]]);
    expect(shape("**unpaired")).toEqual([["**unpaired", ""]]);
    expect(shape("a** b")).toEqual([["a** b", ""]]);
    expect(shape("****")).toEqual([["****", ""]]);
  });
  test("the nearest pair wins, and a pair never spans a line", () => {
    expect(shape("**a **b**")).toEqual([["**a ", ""], ["b", "b"]]);
    expect(shape("**a\nb**")).toEqual([["**a\nb**", ""]]);
  });
  test("markup inside bold is text", () => {
    expect(shape("**<img src=x onerror=alert(1)>**")).toEqual([["<img src=x onerror=alert(1)>", "b"]]);
  });
});

let page: Mounted | null = null;
afterEach(async () => {
  await page?.unmount();
  page = null;
});

test("the 12-02 run's last step: eight bold runs, no ** left, its lines kept", async () => {
  const said = UPSTREAM.trace.filter((e) => e.kind === "said").at(-1)!;
  if (said.kind !== "said") throw new Error("no said event");
  page = await mount(
    <p>
      <Prose text={said.text} />
    </p>,
  );
  const bold = [...page.container.querySelectorAll("strong")].map((s) => s.textContent);
  expect(bold).toHaveLength(8);
  expect(bold[0]).toBe("Diagnosis: payments-api is slow, and checkout-api is waiting on it. The cause is upstream.");
  expect(bold).toContain("Payments.");
  expect(page.container.textContent).not.toContain("**");
  expect(page.container.textContent).toContain("\n- ");
  expect(page.container.querySelectorAll("code").length).toBe(9);
});

describe("thinking, clamped to 3 lines", () => {
  // jsdom lays nothing out: each test sets the paragraph's measured heights.
  function heights(scroll: number, client: number) {
    const proto = HTMLElement.prototype;
    const saved = [Object.getOwnPropertyDescriptor(proto, "scrollHeight"), Object.getOwnPropertyDescriptor(proto, "clientHeight")];
    Object.defineProperty(proto, "scrollHeight", { configurable: true, get: () => scroll });
    Object.defineProperty(proto, "clientHeight", { configurable: true, get: () => client });
    return () => {
      for (const [name, d] of [["scrollHeight", saved[0]], ["clientHeight", saved[1]]] as const) {
        if (d) Object.defineProperty(proto, name, d);
        else delete (proto as unknown as Record<string, unknown>)[name];
      }
    };
  }

  test("a long one: 3 lines and Show more, the whole text in the page; Show less again", async () => {
    const restore = heights(200, 69);
    try {
      page = await mount(<ClampedProse text={"one\ntwo\nthree\nfour"} className="text-[14px]" />);
      const p = page.container.querySelector("p")!;
      expect(p.className).toContain("line-clamp-3");
      expect(p.textContent).toBe("one\ntwo\nthree\nfour");
      const [more] = buttons(page.container, /Show more/);
      expect(more!.getAttribute("aria-expanded")).toBe("false");
      expect(more!.getAttribute("aria-controls")).toBe(p.id);
      await click(more!);
      expect(p.className).not.toContain("line-clamp-3");
      const [less] = buttons(page.container, /Show less/);
      expect(less!.getAttribute("aria-expanded")).toBe("true");
      await click(less!);
      expect(p.className).toContain("line-clamp-3");
    } finally {
      restore();
    }
  });

  test("a short one: no toggle", async () => {
    const restore = heights(46, 46);
    try {
      page = await mount(<ClampedProse text="one line" className="" />);
      expect(page.container.querySelectorAll("button")).toHaveLength(0);
    } finally {
      restore();
    }
  });

  test("every thinking block in a run is clamped", async () => {
    const restore = heights(200, 69);
    try {
      page = await mount(
        <RunPanel kind="latest" incident={RECORDED} demo={null} metrics={null} done onReplay={() => {}} onBackToLive={null} />,
      );
      await page.rerender(
        <RunPanel
          kind="latest"
          incident={RECORDED}
          demo={{ phase: "ready", blocked: null, retry_at: null, injected: null, today: { used: 1, limit: 20 } }}
          metrics={null}
          done
          onReplay={() => {}}
          onBackToLive={null}
        />,
      );
      const thinking = RECORDED.trace.filter((e) => e.kind === "thinking").length;
      expect(buttons(page.container, /Show more/)).toHaveLength(thinking);
    } finally {
      restore();
    }
  });
});

test("the diagnosis comes right after the steps, before what the agent did", async () => {
  page = await mount(
    <RunPanel
      kind="latest"
      incident={RECORDED}
      demo={{ phase: "ready", blocked: null, retry_at: null, injected: null, today: { used: 1, limit: 20 } }}
      metrics={null}
      done
      onReplay={() => {}}
      onBackToLive={null}
    />,
  );
  const titles = [...page.container.querySelectorAll("#run > section h2, #run > section > div > h2")].map((h) => h.textContent);
  const order = ["Diagnosis", "What the agent did", "Fix PR #2"].map((t) => titles.findIndex((x) => x?.startsWith(t)));
  expect(order.every((i) => i > 0)).toBe(true);
  expect(order).toEqual([...order].sort((a, b) => a - b));
});
