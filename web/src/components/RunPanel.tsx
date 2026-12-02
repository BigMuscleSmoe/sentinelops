import type { Demo, IncidentDetail, Metrics } from "../api/contract";
import { clock, dated } from "../lib/format";
import { modeTitle } from "../lib/labels";
import { Answer } from "./Answer";
import { LiveMetrics } from "./LiveMetrics";
import { Pipeline } from "./Pipeline";
import { PrCard } from "./PrCard";
import { Trace } from "./Trace";
import { Badge, Card } from "./ui";

export type RunKind = "live" | "replay" | "latest" | "selected";

interface Props {
  kind: RunKind;
  incident: IncidentDetail | null;
  /** What the panel says while it has no incident to show (a picked run loading). */
  placeholder?: string | null;
  /** Null until the first live document arrives. */
  demo: Demo | null;
  metrics: Metrics | null;
  done: boolean;
  onReplay: () => void;
  /** Ends a replay still playing and shows the run whole: a replay can start by itself, at a limit (WCAG 2.2.2). */
  onSkip?: (() => void) | null;
  onBackToLive: (() => void) | null;
}

function title(kind: RunKind, incident: IncidentDetail | null, done: boolean): { text: string; badge: [string, "warn" | "plain" | "ok"] | null } {
  switch (kind) {
    case "live":
      return { text: "Live run", badge: done ? ["Finished", "ok"] : ["Live", "warn"] };
    case "replay":
      return { text: incident ? `Replay of the run on ${dated(incident.opened_at)}` : "Replay", badge: done ? ["Replayed", "plain"] : ["Replaying", "plain"] };
    case "latest":
      return { text: "Latest run", badge: null };
    case "selected":
      return { text: incident ? `The run on ${dated(incident.opened_at)}` : "Run", badge: null };
  }
}

// Below lg the page is a touch layout: its buttons get 44 px targets (the Phase 5 plan).
const BUTTON = "h-11 rounded-md border border-line px-3 text-[13px] font-medium hover:border-line-strong lg:h-9";

export function RunPanel({ kind, incident, placeholder = null, demo, metrics, done, onReplay, onSkip = null, onBackToLive }: Props) {
  if (demo === null) {
    return (
      <div id="run" className="flex min-w-0 flex-col gap-4">
        <Card>
          <div className="border-b border-line px-4 py-3">
            <h2 className="text-[15px] font-semibold tracking-tight">Latest run</h2>
          </div>
          <p className="px-4 py-4 text-[14px] text-muted">Loading the latest run...</p>
        </Card>
      </div>
    );
  }
  const head = title(kind, incident, done);
  const canReplay = incident !== null && incident.trace.length > 0 && (kind === "latest" || kind === "selected" || (kind === "replay" && done));
  return (
    <div id="run" className="flex min-w-0 scroll-mt-4 flex-col gap-4">
      <Card>
        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 border-b border-line px-4 py-3">
          <div className="min-w-0">
            <h2 className="flex items-center gap-2 text-[15px] font-semibold tracking-tight">
              {head.text}
              {head.badge && <Badge tone={head.badge[1]}>{head.badge[0]}</Badge>}
            </h2>
            {incident && <p className="mt-0.5 truncate font-mono text-[12px] text-muted">incident {incident.id}</p>}
          </div>
          <div className="flex items-center gap-2">
            {onBackToLive && (
              <button type="button" onClick={onBackToLive} className={BUTTON}>
                Back to the live run
              </button>
            )}
            {kind === "replay" && !done && onSkip && (
              <button type="button" onClick={onSkip} className={BUTTON}>
                Skip to the end
              </button>
            )}
            {canReplay && (
              <button type="button" onClick={onReplay} className={BUTTON}>
                {kind === "replay" ? "Replay again" : "Replay it"}
              </button>
            )}
          </div>
        </div>
        {!incident && placeholder && <p className="px-4 pt-3 text-[14px] text-muted">{placeholder}</p>}
        {!incident && demo.injected && (
          <p className="px-4 pt-3 text-[14px] leading-snug text-ink-2">
            {modeTitle(demo.injected.mode)} injected at {clock(demo.injected.at)} UTC. The alarms check every 10 seconds
            and fire when 2 of 3 periods cross their threshold; the agent starts the moment one does.
          </p>
        )}
        <Pipeline incident={incident} demo={demo} />
        {metrics && <LiveMetrics metrics={metrics} />}
      </Card>
      {/* The diagnosis right under the steps, on every width; how the agent got there below it (the user's call, 2026-12-02). */}
      {incident?.answer && <Answer answer={incident.answer} incident={incident} />}
      {incident && incident.trace.length > 0 && <Trace incident={incident} live={kind === "live" || kind === "replay"} />}
      {incident?.pr && <PrCard pr={incident.pr} />}
    </div>
  );
}
