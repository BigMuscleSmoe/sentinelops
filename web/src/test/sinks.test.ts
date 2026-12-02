// No code path can turn text into markup: the page's source uses no HTML sink.
// The CSP's Trusted Types (csp.ts) make any such write throw in the browser;
// this keeps one from being written at all.

import { expect, test } from "vitest";

// Every module under src/ but the tests, as text (Vite's raw import).
const SOURCES = import.meta.glob(["../**/*.{ts,tsx}", "!../test/**"], { query: "?raw", import: "default", eager: true }) as Record<
  string,
  string
>;
const SINKS = [
  "dangerouslySetInnerHTML",
  "innerHTML",
  "outerHTML",
  "insertAdjacentHTML",
  "document.write",
  "srcdoc",
  "createContextualFragment",
  "DOMParser",
  "setHTMLUnsafe",
  "parseHTMLUnsafe",
  "eval(",
  "new Function",
  "javascript:",
];

test("the page's source writes no HTML", () => {
  const found = Object.entries(SOURCES).flatMap(([path, text]) =>
    SINKS.filter((sink) => text.includes(sink)).map((sink) => `${path}: ${sink}`),
  );
  expect(Object.keys(SOURCES)).toContain("../App.tsx");
  expect(Object.keys(SOURCES).length).toBeGreaterThan(15);
  expect(found).toEqual([]);
});
