import { useEffect, useState } from "react";
import { postBreak } from "./api/client";
import type { BreakAnswer, Demo, IncidentDetail, Live, Mode } from "./api/contract";
import { isLivePhase, useDetail, useIncidents, useLive } from "./api/live";
import { BreakPanel, blockedBy, type Viewer } from "./components/BreakPanel";
import { Footer, Header, Intro } from "./components/Frame";
import { RunPanel, type RunKind } from "./components/RunPanel";
import { Timeline } from "./components/Timeline";
import { clock, ms } from "./lib/format";
import { incidentAt, replayEnd, replayStart } from "./lib/replay";
import { loadAnswer, saveAnswer } from "./lib/viewer";

/** At these the page plays the latest run at its real pace (the Phase 5 plan: "at a limit"). */
const PLAYS_AT: ReadonlySet<string> = new Set(["paused", "cooldown", "visitor_day", "daily", "monthly"]);

interface Replay {
  incident: IncidentDetail;
  startWall: number;
  /** Started by the page at a limit, not by the visitor: a live run replaces it. */
  auto: boolean;
}

/**
 * The demo as the page shows it. A break this visitor just started counts at
 * once: the edge may serve the idle document, cached 15 s, from before it.
 */
export function withOwnBreak(live: Live | null, answer: BreakAnswer | null, now: number): Demo | null {
  if (live === null) return null;
  const mine = answer?.ok ? answer.injected : null;
  if (mine && live.demo.phase === "ready" && ms(live.as_of) < ms(mine.at) && ms(mine.fault_ends_at) > now) {
    return { ...live.demo, phase: "fault_active", blocked: "busy", injected: mine };
  }
  return live.demo;
}

function useNow(every: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), every);
    return () => window.clearInterval(id);
  }, [every]);
  return now;
}

const wide = () => window.matchMedia?.("(min-width: 1024px)").matches ?? true;

export function App() {
  const feed = useLive();
  const { live } = feed;
  const incidents = useIncidents(live);
  const [viewer, setViewer] = useState<Viewer>(() => ({ answer: loadAnswer(Date.now()), answeredAt: 0, network: false, sending: false }));
  const [selected, setSelected] = useState<string | null>(null);
  const [replay, setReplay] = useState<Replay | null>(null);
  const now = useNow(replay ? 250 : 1_000);
  const picked = useDetail(selected);

  const demo = withOwnBreak(live, viewer.answer, now);
  const liveRun = demo !== null && isLivePhase(demo.phase);
  // While a fault waits for its alarm, the live document's incident is the last run's, not this one's.
  const followed = liveRun ? (demo.phase === "fault_active" ? null : (live?.incident ?? null)) : (live?.incident ?? null);

  // At a limit, play the latest run; a live run takes over from a replay the page started.
  const block = demo ? blockedBy(demo, viewer, now) : null;
  const playsFor = block && !liveRun && PLAYS_AT.has(block.reason) ? block.reason : null;
  useEffect(() => {
    const latest = live?.incident;
    if (playsFor === null || !latest || latest.trace.length === 0) return;
    setSelected(null);
    setReplay({ incident: latest, startWall: Date.now(), auto: true });
  }, [playsFor]); // only on reaching a limit, not on each new document
  useEffect(() => {
    if (liveRun && replay?.auto) setReplay(null);
  }, [liveRun, replay?.auto]);

  let kind: RunKind;
  let incident: IncidentDetail | null;
  let done = true;
  let placeholder: string | null = null;
  if (replay) {
    const t = replayStart(replay.incident) + (now - replay.startWall);
    kind = "replay";
    incident = incidentAt(replay.incident, t);
    done = t >= replayEnd(replay.incident);
  } else if (selected !== null && selected !== followed?.id) {
    kind = "selected";
    incident = picked.detail;
    if (incident === null) placeholder = picked.failed ? "That run couldn't be loaded. Pick it again to retry." : "Loading that run...";
  } else {
    kind = liveRun ? "live" : "latest";
    incident = followed;
    done = !liveRun || demo.phase === "settling";
  }
  const showsLive = kind === "live";

  const pick = (id: string) => {
    setReplay(null);
    setSelected(id);
    // One column: the run is above the timeline, so take the reader to it.
    if (!wide()) document.getElementById("run")?.scrollIntoView?.({ block: "start" });
  };

  const onBreak = async (mode: Mode) => {
    setViewer((v) => ({ ...v, sending: true, network: false }));
    const got = await postBreak(mode);
    if (got === "network") {
      setViewer((v) => ({ ...v, sending: false, network: true }));
      feed.hurry();
      return;
    }
    saveAnswer(got);
    setViewer({ answer: got, answeredAt: Date.now(), network: false, sending: false });
    if (got.ok) {
      setReplay(null);
      setSelected(null);
    }
    if (got.reason !== "unavailable") feed.hurry(); // the live document shows a start, or what refused it
  };

  return (
    <div className="flex min-h-dvh flex-col">
      <Header />
      <Intro />
      {feed.failed && live && (
        <p role="status" className="mx-auto mb-3 w-full max-w-[1200px] px-4 text-[13px] text-warn md:px-6">
          Can't reach the demo's API; showing what it said at {clock(live.as_of)} UTC. Trying again.
        </p>
      )}
      <main className="mx-auto grid w-full max-w-[1200px] flex-1 content-start gap-4 px-4 pb-12 md:px-6 lg:grid-cols-[320px_minmax(0,1fr)] lg:gap-6">
        <div className="flex min-w-0 flex-col gap-4 lg:order-2">
          <BreakPanel demo={demo} unreachable={feed.failed} viewer={viewer} now={now} onBreak={onBreak} />
          <RunPanel
            kind={kind}
            incident={incident}
            placeholder={placeholder}
            demo={demo}
            metrics={showsLive ? (live?.metrics ?? null) : null}
            done={done}
            onReplay={() => {
              const whole = replay?.incident ?? incident;
              if (whole && whole.trace.length) setReplay({ incident: whole, startWall: Date.now(), auto: false });
            }}
            onSkip={kind === "replay" && !done ? () => setReplay(null) : null}
            onBackToLive={
              liveRun && !showsLive
                ? () => {
                    setReplay(null);
                    setSelected(null);
                  }
                : null
            }
          />
        </div>
        <div className="min-w-0 lg:order-1">
          <Timeline incidents={incidents} selected={incident?.id ?? null} onSelect={pick} />
        </div>
      </main>
      <Footer />
    </div>
  );
}
