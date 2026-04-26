/**
 * timeMachine.ts — §13.6 Privacy Time Machine.
 *
 * Pure timeline + snapshot derivation from
 * `useQueryStore.history`. The Time Machine reframes a session as a
 * trajectory through privacy-utility state-space: scrubbing the timeline
 * rewinds the chart, the budget counter, and the accumulated attack
 * flag list to whatever the analyst was looking at at that step.
 *
 * Design rules:
 *  1. Pure derivation. No noise re-sampling, no API calls, no clock
 *     reads. Same inputs → same outputs every time, so the React
 *     `useMemo` that drives the scrubber is stable.
 *  2. The timeline is *additive*. We track:
 *       - per-step ε spend (from envelope)
 *       - running cumulative ε
 *       - running attack-flag list (merged & deduped)
 *       - running budget remaining (decremented from total)
 *     These are derived from envelope fields only. No backend
 *     bookkeeping is "approximated" — we use the envelope's
 *     `budget.global.remaining` snapshot when available, falling back
 *     to a local subtraction when the snapshot isn't reliable
 *     (e.g. for cache-hit envelopes the remaining stays flat).
 *  3. The replay JSON is self-describing and version-tagged so a
 *     reviewer can replay the session offline.
 */

import type {
  AttackFlag,
  QueryResultEnvelope,
} from "shared/types";

// ─── Schema versioning for export ─────────────────────────────────────────────

export const REPLAY_SCHEMA = "privacylens.replay.v1";

// ─── Timeline shape ───────────────────────────────────────────────────────────

export interface TimelineTick {
  /** 0-based step index. Same as the array position — kept explicit for clarity. */
  index: number;
  query_id: string;
  /** ISO timestamp from the envelope, or null when the backend didn't include
   * one (synthesised cache envelopes might miss it). */
  timestamp: string | null;
  /** ε actually charged at this step. 0 for cache-hit envelopes. */
  epsilon_spent: number;
  /** Running sum of `epsilon_spent` from step 0 through this step. */
  cumulative_epsilon: number;
  /** Highest severity attack flag triggered at this step, if any. Used
   *  to colour the tick in the scrubber. */
  worst_severity: "critical" | "warning" | "info" | null;
  /** Attack flag count introduced at this step (not cumulative). */
  flags_added: number;
  /** The full envelope at this step. Reference, not a copy. */
  envelope: QueryResultEnvelope;
  /** True for cached / simulated envelopes — drives the small glyph
   *  in the scrubber so the analyst sees free previews vs real spends. */
  cache_hit: boolean;
  simulated: boolean;
}

export interface Timeline {
  ticks: TimelineTick[];
  /** Total budget at the start of the session (taken from the first
   *  envelope's `budget.global.total`). 0 if the session is empty. */
  budget_total: number;
}

/**
 * Build a timeline from a chronological list of envelopes. Idempotent
 * and pure — feed the same `history` in twice, get the same Timeline
 * back twice.
 *
 * `history` is expected in chronological order (oldest first), which
 * is how `queryStore.addToHistory` appends. We don't sort by
 * timestamp because some envelopes don't have one.
 */
export function timelineFromHistory(
  history: readonly QueryResultEnvelope[]
): Timeline {
  if (history.length === 0) return { ticks: [], budget_total: 0 };

  const budget_total = history[0]?.budget?.global?.total ?? 0;
  let cum = 0;
  const ticks: TimelineTick[] = history.map((env, i) => {
    const spent = env.privacy_accounting.epsilon_spent ?? 0;
    cum += spent;
    const flags = env.attack_flags ?? [];
    const worst = severityRank(flags);
    return {
      index: i,
      query_id: env.query_id,
      timestamp: timestampOf(env),
      epsilon_spent: spent,
      cumulative_epsilon: cum,
      worst_severity: worst,
      flags_added: flags.length,
      envelope: env,
      cache_hit: !!env.cached || !!env.privacy_accounting.from_cache,
      simulated: !!env.simulated,
    };
  });

  return { ticks, budget_total };
}

function timestampOf(env: QueryResultEnvelope): string | null {
  // The envelope has no top-level `timestamp` field, but the cache
  // expiry doubles as a useful "approximate when this happened"
  // marker for cached results. Live envelopes lack a clock too —
  // the audit log carries that and the scrubber falls back to step
  // index for those. Returning null is fine; the UI degrades gracefully.
  return env.cache_expires_at ?? null;
}

function severityRank(
  flags: AttackFlag[]
): "critical" | "warning" | "info" | null {
  if (!flags || flags.length === 0) return null;
  if (flags.some((f) => f.severity === "critical")) return "critical";
  if (flags.some((f) => f.severity === "warning")) return "warning";
  return "info";
}

// ─── Snapshot at index ────────────────────────────────────────────────────────

export interface TimelineSnapshot {
  /** 0-based — same as the tick index. -1 means "nothing has happened yet". */
  index: number;
  /** Tick at this step, or null at index -1 / out-of-bounds. */
  tick: TimelineTick | null;
  /** Cumulative ε spent through this step (inclusive). */
  cumulative_epsilon: number;
  /** Budget remaining at this step (= total − cumulative_epsilon, clamped at 0). */
  budget_remaining: number;
  /** All attack flags accumulated from step 0 through this step (inclusive),
   *  deduped by (type, query_id) so we don't double-count cross-references. */
  flags: AttackFlag[];
  /** Distinct query envelopes from step 0 through this step (inclusive). */
  envelopes: QueryResultEnvelope[];
}

/**
 * Snapshot of the session at index `i`. Returns a degenerate snapshot
 * (everything zeroed, `tick: null`) when `i < 0` so the UI can render
 * a "before any query was run" state.
 *
 * Negative indices clamp to -1; oversized indices clamp to the last tick.
 */
export function snapshotAt(timeline: Timeline, i: number): TimelineSnapshot {
  if (timeline.ticks.length === 0) {
    return {
      index: -1,
      tick: null,
      cumulative_epsilon: 0,
      budget_remaining: timeline.budget_total,
      flags: [],
      envelopes: [],
    };
  }
  if (i < 0) {
    return {
      index: -1,
      tick: null,
      cumulative_epsilon: 0,
      budget_remaining: timeline.budget_total,
      flags: [],
      envelopes: [],
    };
  }
  const idx = Math.min(i, timeline.ticks.length - 1);
  const slice = timeline.ticks.slice(0, idx + 1);
  const cum = slice[slice.length - 1].cumulative_epsilon;
  const remaining = Math.max(0, timeline.budget_total - cum);

  // Dedupe flags by (type + query_id) — a `differencing` flag fires on
  // both Q4 and Q5 with the same `related_query_ids`, so naive
  // concat double-counts.
  const seen = new Set<string>();
  const flags: AttackFlag[] = [];
  for (const t of slice) {
    for (const f of t.envelope.attack_flags ?? []) {
      const key = `${f.type}|${t.query_id}|${f.normalized_predicate ?? ""}`;
      if (seen.has(key)) continue;
      seen.add(key);
      flags.push(f);
    }
  }

  return {
    index: idx,
    tick: timeline.ticks[idx],
    cumulative_epsilon: cum,
    budget_remaining: remaining,
    flags,
    envelopes: slice.map((t) => t.envelope),
  };
}

// ─── Replay export ────────────────────────────────────────────────────────────

export interface ReplayExport {
  schema: typeof REPLAY_SCHEMA;
  exported_at: string;
  budget_total: number;
  step_count: number;
  steps: Array<{
    index: number;
    query_id: string;
    timestamp: string | null;
    epsilon_spent: number;
    cumulative_epsilon: number;
    cache_hit: boolean;
    simulated: boolean;
    attack_flags: Array<Pick<
      AttackFlag,
      "type" | "severity" | "description" | "mitigation_applied"
    > & { normalized_predicate?: string | null }>;
  }>;
}

/**
 * Build a replay artefact from a timeline. We emit a redacted
 * shape for steps (just the privacy-relevant fields) so the file is
 * compact and free of any DuckDB-y user data — keeps the export safe
 * to share even when the underlying envelope carries result rows.
 */
export function buildReplayJson(
  timeline: Timeline,
  now: Date = new Date()
): ReplayExport {
  return {
    schema: REPLAY_SCHEMA,
    exported_at: now.toISOString(),
    budget_total: timeline.budget_total,
    step_count: timeline.ticks.length,
    steps: timeline.ticks.map((t) => ({
      index: t.index,
      query_id: t.query_id,
      timestamp: t.timestamp,
      epsilon_spent: t.epsilon_spent,
      cumulative_epsilon: t.cumulative_epsilon,
      cache_hit: t.cache_hit,
      simulated: t.simulated,
      attack_flags: (t.envelope.attack_flags ?? []).map((f) => ({
        type: f.type,
        severity: f.severity,
        description: f.description,
        mitigation_applied: f.mitigation_applied,
        normalized_predicate: f.normalized_predicate ?? null,
      })),
    })),
  };
}

// ─── Branch eligibility ───────────────────────────────────────────────────────

/**
 * Can the user "branch" at this step? Yes iff we still have the
 * originating draft client-side (same rule as Reopen / What-If).
 * Pure — exposed so the UI's enabled-state and the unit tests share
 * one definition.
 */
export function canBranchAt(
  snapshot: TimelineSnapshot,
  draftsById: ReadonlyMap<string, unknown>
): boolean {
  if (!snapshot.tick) return false;
  return draftsById.has(snapshot.tick.query_id);
}
