// This visitor's own limits. /api/live is cached and the same for everyone, so
// the per-visitor ones (the 20-minute cooldown, 3 a day) come only in the
// break's answer, which the page keeps (contract.ts, Demo). It's kept in
// sessionStorage, for this tab only, so a reload still knows it; the server
// refuses on its own records either way. Only the answer's reason and times
// are kept: never an address or anything sent.

import { asBreakAnswer } from "../api/client";
import type { BreakAnswer } from "../api/contract";
import { ms } from "./format";

const KEY = "sentinelops.break";

/** An answer still worth keeping: one whose retry time hasn't passed. */
export const current = (a: BreakAnswer | null, now: number): BreakAnswer | null =>
  a !== null && a.retry_at !== null && ms(a.retry_at) > now ? a : null;

export function loadAnswer(now: number): BreakAnswer | null {
  try {
    const raw = window.sessionStorage.getItem(KEY);
    return raw === null ? null : current(asBreakAnswer(JSON.parse(raw)), now);
  } catch {
    return null; // storage off, or a value this page didn't write
  }
}

export function saveAnswer(a: BreakAnswer): void {
  try {
    if (a.retry_at === null) window.sessionStorage.removeItem(KEY);
    else window.sessionStorage.setItem(KEY, JSON.stringify(a));
  } catch {
    // storage off: the answer lives as long as the page
  }
}
