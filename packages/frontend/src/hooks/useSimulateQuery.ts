/**
 * useSimulateQuery — fire POST /v1/queries/simulate when enabled.
 *
 * Simulation is free (ε = 0) and returns the same QueryResultEnvelope shape.
 * The hook is gated behind an `enabled` flag so the caller can control when
 * the simulation fires (typically on draft change, but not before the user
 * asks for a preview).
 */
import { useQuery } from "@tanstack/react-query";
import { apiPost } from "../lib/api";
import { useBudgetStore } from "../stores/budgetStore";
import { useQueryStore } from "../stores/queryStore";
import { buildQueryPayload } from "../lib/queryDraft";
import type { QueryDraft } from "../types/query-draft";
import type { QueryResultEnvelope } from "shared/types";

export function useSimulateQuery(draft: QueryDraft | null, enabled: boolean) {
  const applyServerSnapshot = useBudgetStore((s) => s.applyServerSnapshot);
  const rememberDraft = useQueryStore((s) => s.rememberDraft);

  return useQuery<QueryResultEnvelope, Error>({
    queryKey: ["simulate", draft?.fingerprint ?? "none"],
    queryFn: async () => {
      if (!draft) throw new Error("No draft");
      const result = await apiPost<QueryResultEnvelope>(
        "/v1/queries/simulate",
        buildQueryPayload(draft)
      );
      applyServerSnapshot(result.budget);
      // Remember the draft under the simulation's synthetic query_id so
      // §13.1 Export/Reopen round-tripping also works for simulated envelopes.
      rememberDraft(result.query_id, draft);
      return result;
    },
    enabled: enabled && draft !== null && draft.isValid,
    staleTime: 5 * 60_000,
    retry: false,
  });
}
