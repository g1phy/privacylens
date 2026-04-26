/**
 * attackReplay.ts — §13.5 Attack Replay Theater.
 *
 * Pure transformation: turn a flat list of audit entries into an
 * ordered sequence of "replay steps" — one step per attack flag —
 * with a deterministic adversary-information score that lets the
 * theater UI render a posterior bar per step.
 *
 * Design rules:
 *  1. Pure derivation. Same inputs → same steps every time. The score
 *     uses *only* fields the backend already publishes
 *     (severity, cluster_size, normalized_predicate, similarity).
 *     No fake ML, no real user data is ever read.
 *  2. The score is monotonically non-decreasing as the playback
 *     proceeds — that's the "adversary knows more after each step"
 *     intuition. We compute the per-step delta and the cumulative
 *     posterior.
 *  3. Empty-history-friendly. When there are zero flags we emit a
 *     single example step (clearly marked `EXAMPLE`) so the
 *     theater isn't a blank screen on a fresh demo.
 *
 * See frontend.md §13.5 for the spec.
 */

import type {
  AttackFlag,
  AttackSeverity,
  AttackType,
  AuditEntry,
} from "shared/types";

// ─── Step shape ──────────────────────────────────────────────────────────────

/** Friendly-ish narratives for each AttackType — used as the headline. */
export const ATTACK_NARRATIVES: Record<AttackType, string> = {
  differencing:
    "Differencing — paired predicates that subtract to a single record. Composition can recover the row even with noise.",
  averaging:
    "Averaging — repeated near-identical queries cancel noise out of a fixed target. Each repeat narrows the posterior.",
  probing:
    "Probing — sweeping a numeric column with adjacent thresholds to localise a specific value.",
  cross_user_correlation:
    "Cross-user correlation — predicates that align across users; an adversary can intersect them to re-identify.",
};

export interface AttackReplayStep {
  /** 0-based step index in the playback. */
  index: number;
  /** Source query that triggered the flag. */
  query_id: string;
  /** ISO timestamp of the audit entry. */
  timestamp: string;
  flag: AttackFlag;
  /** Human-readable narrative for this attack type. */
  narrative: string;
  /** "What PrivacyLens did about it" — same as `flag.mitigation_applied`,
   *  surfaced as a top-level field for the UI's caption row. */
  mitigation: string;
  /** Per-step contribution to the adversary posterior, in [0, 1]. */
  step_information: number;
  /** Cumulative adversary information through this step (inclusive),
   *  in [0, 1]. Monotonically non-decreasing. */
  cumulative_information: number;
  /** True for synthetic example steps — the UI labels them as "EXAMPLE". */
  is_example: boolean;
}

// ─── Severity → information weight ───────────────────────────────────────────

/**
 * Map severity to a base-10 fraction of "how much an adversary
 * learns" from one flag. The numbers are not a calibrated posterior
 * — they encode the documented severity ordering and saturate well
 * before 1.0 so chained flags don't immediately peg the bar.
 */
export function severityWeight(s: AttackSeverity): number {
  switch (s) {
    case "critical":
      return 0.35;
    case "warning":
      return 0.18;
    case "info":
      return 0.05;
  }
}

// ─── Cluster bonus ───────────────────────────────────────────────────────────

/**
 * Cluster-size and similarity nudge the per-step score upward. The
 * bonus is bounded so a flag with a wildly large cluster doesn't
 * peg the bar by itself.
 *
 *   - cluster ≥ 2 contributes max 0.10 (tail-off via 1 − 1/k).
 *   - similarity contributes max 0.10 (linear, since it's already in
 *     [0, 1]).
 */
export function attackBonus(flag: AttackFlag): number {
  const cluster = flag.cluster_size ?? 0;
  const sim = flag.similarity_score ?? 0;
  const clusterBonus = cluster >= 2 ? 0.1 * (1 - 1 / cluster) : 0;
  const simBonus = Number.isFinite(sim)
    ? Math.max(0, Math.min(1, sim)) * 0.1
    : 0;
  return clusterBonus + simBonus;
}

// ─── Step construction ───────────────────────────────────────────────────────

/**
 * Per-step information contribution. Pure: same flag → same number
 * every time.
 *
 * Saturates at 0.45 so even a critical + perfect-similarity +
 * unbounded-cluster flag can only spend half the bar in one go.
 * Cumulative posterior across multiple flags is the place where
 * chains are visible.
 */
export function stepInformation(flag: AttackFlag): number {
  const raw = severityWeight(flag.severity) + attackBonus(flag);
  return Math.min(0.45, Math.max(0, raw));
}

/**
 * Build the replay sequence from a chronological audit list (oldest
 * first, the order `/v1/audit` returns). Audit entries with no
 * attack flags are skipped — there's nothing to replay there.
 *
 * If the input has zero flagged entries, we emit one synthetic
 * EXAMPLE step so the theater is never blank on a fresh demo
 * environment.
 */
export function buildReplaySteps(
  entries: readonly AuditEntry[]
): AttackReplayStep[] {
  const flagged: { entry: AuditEntry; flag: AttackFlag }[] = [];
  for (const e of entries) {
    for (const f of e.attack_flags ?? []) {
      flagged.push({ entry: e, flag: f });
    }
  }

  if (flagged.length === 0) return [exampleStep()];

  let cum = 0;
  return flagged.map(({ entry, flag }, i) => {
    const step = stepInformation(flag);
    cum = Math.min(1, cum + step);
    return {
      index: i,
      query_id: entry.query_id,
      timestamp: entry.timestamp,
      flag,
      narrative: ATTACK_NARRATIVES[flag.type] ?? flag.description,
      mitigation: flag.mitigation_applied,
      step_information: step,
      cumulative_information: cum,
      is_example: false,
    };
  });
}

function exampleStep(): AttackReplayStep {
  const exampleFlag: AttackFlag = {
    type: "differencing",
    severity: "warning",
    description:
      "EXAMPLE: a paired (WHERE age >= 30) and (WHERE age >= 30 AND user_id != X) would let an adversary subtract them and recover X's contribution.",
    related_query_ids: ["example-q1", "example-q2"],
    mitigation_applied: "noise_added",
    normalized_predicate: "age >= 30 AND user_id != ?",
    similarity_score: 0.95,
    cluster_size: 2,
  };
  return {
    index: 0,
    query_id: "example-q2",
    timestamp: new Date(0).toISOString(),
    flag: exampleFlag,
    narrative: ATTACK_NARRATIVES.differencing,
    mitigation: exampleFlag.mitigation_applied,
    step_information: stepInformation(exampleFlag),
    cumulative_information: stepInformation(exampleFlag),
    is_example: true,
  };
}

// ─── Playback helpers ────────────────────────────────────────────────────────

/**
 * Clamp a playback position to a valid step index. Returns 0 when
 * there are no steps (the UI handles that as "nothing to play").
 */
export function clampStep(steps: readonly AttackReplayStep[], i: number): number {
  if (steps.length === 0) return 0;
  if (i < 0) return 0;
  if (i >= steps.length) return steps.length - 1;
  return Math.floor(i);
}

/**
 * One-step caption used as the visible alt-text / aria-label on the
 * step display. Pure so tests can assert exact text without rendering.
 */
export function stepCaption(step: AttackReplayStep): string {
  const tag = step.is_example ? "[EXAMPLE] " : "";
  const pred = step.flag.normalized_predicate
    ? ` · predicate: ${step.flag.normalized_predicate}`
    : "";
  return `${tag}step ${step.index + 1}: ${step.flag.type} (${step.flag.severity})${pred}`;
}
