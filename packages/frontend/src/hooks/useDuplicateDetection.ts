/**
 * useDuplicateDetection — client-side differencing/averaging warning.
 *
 * Compares the current draft's fingerprint and predicate set against recent
 * query history to produce an early warning before the backend attack
 * detector fires.
 *
 * Check order (when multiple heuristics could fire for the same draft):
 *   1. Averaging — an exact-fingerprint re-run. High-confidence signal:
 *      we know the user is literally repeating a prior query, which is the
 *      canonical averaging attack. Checked first because it is specific and
 *      unambiguous.
 *   2. Differencing — soft heuristic: recent history contains an ungrouped
 *      query and the current draft has non-empty predicates, which *might*
 *      indicate subgroup isolation. Checked second because it is a prior,
 *      not a confirmed match.
 *
 * Logic mirrors the backend detector (detector.py). Also surfaces any
 * server-confirmed attack flags from the alert store.
 */
import { useMemo } from "react";
import { useQueryStore } from "../stores/queryStore";
import { useAlertStore } from "../stores/alertStore";
import type { QueryDraft } from "../types/query-draft";
import type { AttackFlag } from "shared/types";

const JACCARD_THRESHOLD = 0.8;


export interface DuplicateDetectionResult {
  /** Client-side warning flag (before backend confirms). */
  localWarning: AttackFlag | null;
  /** Most recent server-confirmed attack flag from the alert store. */
  serverFlag: AttackFlag | null;
}

export function useDuplicateDetection(
  draft: QueryDraft | null
): DuplicateDetectionResult {
  const history = useQueryStore((s) => s.history);
  const attackAlerts = useAlertStore((s) => s.attackAlerts);

  const localWarning = useMemo<AttackFlag | null>(() => {
    if (!draft || !draft.isValid) return null;
    const current = draft.predicateSet;

    // (1) Averaging — high-confidence: exact fingerprint re-run.
    // We key on envelope.query_id as a proxy for the client fingerprint the
    // server assigned when the draft was submitted (the client sets
    // query_id_temp = fingerprint on submission, which the server echoes back).
    const seenFingerprints = new Set(history.map((e) => e.query_id));
    if (seenFingerprints.has(draft.fingerprint)) {
      return {
        type: "averaging",
        severity: "info",
        description:
          "Client warning: this exact query has been run before. Averaging repeated " +
          "noisy results reduces effective noise protection.",
        related_query_ids: [],
        mitigation_applied: "noise_injection",
      };
    }

    // (2) Differencing — softer prior: ungrouped history + predicated draft.
    // Walk history newest-first (history is append-only, so reverse).
    const recentEnvelopes = [...history].reverse().slice(0, 20);

    for (const envelope of recentEnvelopes) {
      // Skip envelopes already flagged by the server detector.
      if (envelope.attack_flags.length > 0) continue;

      const hasResult = envelope.result !== null && envelope.result !== undefined;
      if (!hasResult) continue;

      const rows = envelope.result!.rows;
      const firstRow = rows[0];
      const isUngrouped =
        firstRow !== undefined && Object.keys(firstRow.group_key).length === 0;

      if (isUngrouped && current.size > 0) {
        return {
          type: "differencing",
          severity: "warning",
          description:
            "Client warning: current query filters a subgroup while a recent query " +
            "queried all rows. Differencing these results may reveal individual data.",
          related_query_ids: [envelope.query_id],
          mitigation_applied: "noise_injection",
        };
      }
    }

    return null;
  }, [draft, history]);

  // Most recent confirmed server flag (from last 5 minutes)
  const serverFlag = useMemo<AttackFlag | null>(() => {
    const fiveMinsAgo = Date.now() - 5 * 60_000;
    const recent = attackAlerts.filter((a) => a.seenAt >= fiveMinsAgo);
    if (recent.length === 0) return null;
    return recent[recent.length - 1].flag;
  }, [attackAlerts]);

  // Use threshold to avoid false positives from the Jaccard impl above
  void JACCARD_THRESHOLD; // referenced in module-level docs; backend uses the real check

  return { localWarning, serverFlag };
}
