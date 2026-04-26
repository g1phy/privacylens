/**
 * sessionPlanner — pure arithmetic for the Session Budget Planner.
 *
 * A "plan" is an ordered list of PlanCards; each card carries a draft
 * SQL + ε + mechanism that the user wants to run later. The planner's
 * job is accounting: which cards fit inside `budgetCap`, what's the
 * cumulative ε burn after each card, and how to automatically scale the
 * plan so the total fits.
 *
 * None of this talks to the backend — the commit step lives in the
 * component and reuses useSubmitQuery.
 */
import type { DraftMechanism } from "../types/query-draft";

export interface PlanCard {
  id: string;
  /** Human-readable label for the card (defaults to "Step N"). */
  label: string;
  datasetId: string;
  sql: string;
  epsilon: number;
  mechanism: DraftMechanism;
  delta?: number;
  minGroupSize: number;
  /** Commit-time state — set by the Planner component as it runs cards. */
  commitStatus?: "idle" | "running" | "succeeded" | "failed";
  commitError?: string;
  committedQueryId?: string;
}

/** Running total of ε up to and including card i, in card order. */
export function cumulativeEpsilons(cards: PlanCard[]): number[] {
  const out: number[] = [];
  let acc = 0;
  for (const c of cards) {
    acc += c.epsilon;
    out.push(acc);
  }
  return out;
}

export interface PlanTotals {
  total: number;
  /** First card index (0-based) that would push the plan over `budgetCap`,
   * or null if every card fits. */
  firstOverIndex: number | null;
  /** Absolute deficit (total − cap) — 0 when the plan fits. */
  deficit: number;
  /** True if even running the first card alone would exceed the cap. */
  budgetExhausted: boolean;
}

export function planTotals(cards: PlanCard[], budgetCap: number): PlanTotals {
  const cum = cumulativeEpsilons(cards);
  const total = cum.length > 0 ? cum[cum.length - 1] : 0;
  let firstOverIndex: number | null = null;
  for (let i = 0; i < cum.length; i++) {
    if (cum[i] > budgetCap + 1e-9) {
      firstOverIndex = i;
      break;
    }
  }
  return {
    total,
    firstOverIndex,
    deficit: Math.max(0, total - budgetCap),
    budgetExhausted: cards.length > 0 && cards[0].epsilon > budgetCap + 1e-9,
  };
}

/**
 * Deterministic rebalance heuristic: proportional-shrink.
 *
 * When the plan's total ε exceeds the budget cap, every card's ε is scaled
 * by `cap / total` so the new total equals the cap exactly. Each card is
 * then clamped to a configurable floor (default 0.05) so we never hand the
 * backend an ε that would round to zero in the bin snapper.
 *
 * If the plan already fits, the cards are returned unchanged — this is
 * not an "equalise to budget" function, it's a "shrink-to-fit" function.
 *
 * Returns a new array; input is not mutated.
 */
export function rebalancePlan(
  cards: PlanCard[],
  budgetCap: number,
  floor: number = 0.05
): PlanCard[] {
  if (cards.length === 0) return [];
  const total = cards.reduce((s, c) => s + c.epsilon, 0);
  if (total <= budgetCap + 1e-9) return cards.map((c) => ({ ...c }));
  const effectiveCap = Math.max(budgetCap, cards.length * floor);
  const scale = effectiveCap / total;
  return cards.map((c) => ({
    ...c,
    epsilon: Math.max(floor, Math.round(c.epsilon * scale * 100) / 100),
    // clear any stale commit state so the user re-confirms
    commitStatus: "idle" as const,
    commitError: undefined,
    committedQueryId: undefined,
  }));
}

/** Minted id for new cards — not cryptographic; only unique within a session. */
let _cardSeq = 0;
export function mintCardId(): string {
  _cardSeq += 1;
  return `card-${Date.now()}-${_cardSeq}`;
}

export function makeEmptyCard(params: {
  datasetId: string;
  index: number;
  epsilon?: number;
}): PlanCard {
  return {
    id: mintCardId(),
    label: `Step ${params.index + 1}`,
    datasetId: params.datasetId,
    sql: "",
    epsilon: params.epsilon ?? 0.5,
    mechanism: "auto",
    minGroupSize: 5,
    commitStatus: "idle",
  };
}
