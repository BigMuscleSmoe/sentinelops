// Reading the API over time (the Phase 5 plan's "read by polling"):
// GET /api/live every 2 s while a break or run is live and every 20 s
// otherwise, never while the tab is hidden, at once when it shows again. The
// timeline and an incident's detail are read when they can have changed.

import { useCallback, useEffect, useRef, useState } from "react";
import { getIncident, getIncidents, getLive } from "./client";
import type { IncidentDetail, IncidentSummary, Live, Phase } from "./contract";
import { ms } from "../lib/format";

export const FAST_MS = 2_000;
export const SLOW_MS = 20_000;
/** After a started break, poll fast for this long: the edge may hold the idle document 15 s more. */
export const HURRY_MS = 60_000;

export const isLivePhase = (p: Phase): boolean => p !== "ready" && p !== "paused";

export interface LiveFeed {
  live: Live | null;
  /** The last read failed; the page keeps showing the one before. */
  failed: boolean;
  /** Read now, then fast for a minute (a break just started). */
  hurry: () => void;
}

export function useLive(): LiveFeed {
  const [live, setLive] = useState<Live | null>(null);
  const [failed, setFailed] = useState(false);
  const latest = useRef<Live | null>(null);
  const fastUntil = useRef(0);
  const readNow = useRef<() => void>(() => {});

  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;

    const schedule = () => {
      window.clearTimeout(timer);
      if (stopped || document.visibilityState === "hidden") return;
      const shown = latest.current;
      const fast = (shown !== null && isLivePhase(shown.demo.phase)) || Date.now() < fastUntil.current;
      timer = window.setTimeout(read, fast ? FAST_MS : SLOW_MS);
    };

    const read = async () => {
      try {
        const next = await getLive();
        if (stopped) return;
        // A cached copy older than the one shown (another edge, a slow answer) is dropped.
        if (latest.current === null || ms(next.as_of) >= ms(latest.current.as_of)) {
          latest.current = next;
          setLive(next);
        }
        setFailed(false);
      } catch {
        if (!stopped) setFailed(true);
      }
      schedule();
    };

    readNow.current = () => {
      window.clearTimeout(timer);
      void read();
    };
    const onVisibility = () => {
      if (document.visibilityState === "visible") readNow.current();
      else window.clearTimeout(timer);
    };
    document.addEventListener("visibilitychange", onVisibility);
    void read();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, []);

  const hurry = useCallback(() => {
    fastUntil.current = Date.now() + HURRY_MS;
    readNow.current();
  }, []);

  return { live, failed, hurry };
}

const summaryOf = (d: IncidentDetail): IncidentSummary => {
  const { trace: _trace, answer: _answer, pr: _pr, ...summary } = d;
  return summary;
};

/**
 * The timeline: GET /api/incidents, read again whenever the live document's
 * incident or phase changes. The live document's incident is newer than the
 * list's copy (the list is cached 15 s), so it replaces or heads the list.
 */
export function useIncidents(live: Live | null): IncidentSummary[] | null {
  const [list, setList] = useState<IncidentSummary[] | null>(null);
  const shown = live?.incident ?? null;
  const key = live === null ? null : [live.demo.phase, shown?.id, shown?.status, shown?.pr_state, shown?.closed_at].join("|");

  useEffect(() => {
    if (key === null) return;
    let stopped = false;
    getIncidents().then(
      (found) => {
        if (!stopped) setList(found.incidents);
      },
      () => {}, // the timeline keeps its last list
    );
    return () => {
      stopped = true;
    };
  }, [key]);

  if (list === null) return shown ? [summaryOf(shown)] : null;
  if (!shown) return list;
  const at = list.findIndex((i) => i.id === shown.id);
  if (at >= 0) return list.map((i, n) => (n === at ? summaryOf(shown) : i));
  return [summaryOf(shown), ...list].sort((a, b) => ms(b.opened_at) - ms(a.opened_at));
}

/** GET /api/incidents/{id} for a picked timeline row; kept per ID for the page's life. */
export function useDetail(id: string | null): { detail: IncidentDetail | null; failed: boolean } {
  const [found, setFound] = useState<Record<string, IncidentDetail | null>>({});
  const [failed, setFailed] = useState<string | null>(null);

  useEffect(() => {
    if (id === null || id in found) return;
    let stopped = false;
    setFailed(null);
    getIncident(id).then(
      (detail) => {
        if (!stopped) setFound((f) => ({ ...f, [id]: detail }));
      },
      () => {
        if (!stopped) setFailed(id);
      },
    );
    return () => {
      stopped = true;
    };
  }, [id, found]);

  return { detail: id === null ? null : (found[id] ?? null), failed: id !== null && (failed === id || found[id] === null) };
}
