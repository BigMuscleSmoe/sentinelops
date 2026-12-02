// The page's only network code: the four routes of contract.ts, same-origin,
// no credentials. Answers are checked for the contract's version and shape
// before the page uses them; anything else is an error, never shown as text.

import {
  API_VERSION,
  INCIDENT_ID,
  type BreakAnswer,
  type BreakReason,
  type IncidentDetail,
  type Incidents,
  type Live,
  type Mode,
} from "./contract";

export class ApiError extends Error {
  constructor(readonly status: number) {
    super(`API answered ${status}`);
  }
}

const isObject = (x: unknown): x is Record<string, unknown> => typeof x === "object" && x !== null && !Array.isArray(x);

async function getJson(path: string): Promise<unknown> {
  const r = await fetch(path, { headers: { Accept: "application/json" }, credentials: "omit" });
  if (!r.ok) throw new ApiError(r.status);
  return r.json();
}

function versioned<T>(body: unknown): T {
  if (!isObject(body) || body.v !== API_VERSION) throw new ApiError(0);
  return body as T;
}

export const getLive = async (): Promise<Live> => {
  const live = versioned<Live>(await getJson("/api/live"));
  if (!isObject(live.demo) || !isObject(live.demo.today)) throw new ApiError(0);
  return live;
};

export const getIncidents = async (): Promise<Incidents> => {
  const list = versioned<Incidents>(await getJson("/api/incidents"));
  if (!Array.isArray(list.incidents)) throw new ApiError(0);
  return list;
};

/** One incident with its trace; null when the API has none by that ID. */
export async function getIncident(id: string): Promise<IncidentDetail | null> {
  if (!INCIDENT_ID.test(id)) return null; // the path is built only from an ID of the contract's form
  try {
    const detail = await getJson(`/api/incidents/${id}`);
    if (!isObject(detail) || detail.id !== id || !Array.isArray(detail.trace)) throw new ApiError(0);
    return detail as unknown as IncidentDetail;
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return null;
    throw e;
  }
}

const REASONS: readonly BreakReason[] = ["started", "busy", "cooldown", "visitor_day", "daily", "monthly", "paused", "unavailable"];
const ISO = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z$/;
const MODES: readonly Mode[] = ["bad_deploy", "db_pool_exhaustion", "downstream_timeout"];

export const UNAVAILABLE: BreakAnswer = { ok: false, reason: "unavailable", retry_at: null, injected: null };

/** A BreakAnswer as the contract types it, else null. */
export function asBreakAnswer(x: unknown): BreakAnswer | null {
  if (!isObject(x) || typeof x.ok !== "boolean" || !REASONS.includes(x.reason as BreakReason)) return null;
  if (x.ok !== (x.reason === "started")) return null;
  if (x.retry_at !== null && !(typeof x.retry_at === "string" && ISO.test(x.retry_at))) return null;
  let injected: BreakAnswer["injected"] = null;
  if (x.injected !== null && x.injected !== undefined) {
    const i = x.injected;
    if (!isObject(i) || !MODES.includes(i.mode as Mode) || typeof i.at !== "string" || !ISO.test(i.at)) return null;
    if (typeof i.fault_ends_at !== "string" || !ISO.test(i.fault_ends_at)) return null;
    injected = { mode: i.mode as Mode, at: i.at, fault_ends_at: i.fault_ends_at };
  }
  return { ok: x.ok, reason: x.reason as BreakReason, retry_at: x.retry_at as string | null, injected };
}

/** Lowercase hex SHA-256: OAC signs the break's body, so the page sends its hash (contract.ts, edge rules). */
export async function sha256Hex(text: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

export const breakBody = (mode: Mode): string => JSON.stringify({ mode });

/**
 * POST /api/break. The function answers 200, 409, 429, or 503 with a
 * BreakAnswer; anything else (an edge refusal, WAF's 403, an origin error) is
 * "unavailable". "network" means no answer came, so whether it started is
 * unknown until the next live document.
 */
export async function postBreak(mode: Mode): Promise<BreakAnswer | "network"> {
  const body = breakBody(mode);
  let r: Response;
  try {
    r = await fetch("/api/break", {
      method: "POST",
      headers: { "Content-Type": "application/json", "x-amz-content-sha256": await sha256Hex(body) },
      body,
      credentials: "omit",
      cache: "no-store",
    });
  } catch {
    return "network";
  }
  if (![200, 409, 429, 503].includes(r.status)) return UNAVAILABLE;
  let answer: unknown;
  try {
    answer = await r.json();
  } catch {
    return UNAVAILABLE;
  }
  if (r.status === 429 && isObject(answer) && answer.Reason === KILL_SWITCH_THROTTLE) return PAUSED;
  return asBreakAnswer(answer) ?? UNAVAILABLE;
}

/**
 * The kill switch's second layer, the break function's reserved concurrency 0
 * (README, "Kill switch"): Lambda refuses before the function runs, with its
 * own 429 body (seen live 2026-12-02), and the edge can't rewrite it, since a
 * viewer-response function doesn't run on an origin's 400 or above. Nothing
 * else sets that concurrency, so this answer is read as the one the function
 * gives with the switch's first layer on. An account-wide throttle
 * (ConcurrentInvocationLimitExceeded) stays unavailable.
 */
const KILL_SWITCH_THROTTLE = "ReservedFunctionConcurrentInvocationLimitExceeded";
export const PAUSED: BreakAnswer = { ok: false, reason: "paused", retry_at: null, injected: null };
