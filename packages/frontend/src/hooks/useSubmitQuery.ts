import { useMutation, useQueryClient } from "@tanstack/react-query";
import { apiGet, apiPost } from "../lib/api";
import { useBudgetStore } from "../stores/budgetStore";
import { useQueryStore } from "../stores/queryStore";
import { buildQueryPayload } from "../lib/queryDraft";
import type { QueryDraft } from "../types/query-draft";
import type { BudgetResponse, QueryResultEnvelope, ErrorResponse } from "shared/types";

interface MutationContext {
  queryIdTemp: string;
}

export function useSubmitQuery() {
  const budgetStore = useBudgetStore();
  const applyServerSnapshot = useBudgetStore((s) => s.applyServerSnapshot);
  const queryStore = useQueryStore();
  const queryClient = useQueryClient();

  return useMutation<QueryResultEnvelope, ErrorResponse, QueryDraft, MutationContext>({
    mutationFn: (draft) =>
      apiPost<QueryResultEnvelope>("/v1/queries", buildQueryPayload(draft)),

    onMutate: (draft): MutationContext => {
      budgetStore.addReservation(draft.query_id_temp, draft.epsilon);
      queryStore.setPending(draft.query_id_temp);
      return { queryIdTemp: draft.query_id_temp };
    },

    onSuccess: (envelope, _draft, context) => {
      budgetStore.removeReservation(context.queryIdTemp);
      budgetStore.applyServerSnapshot(envelope.budget);
      queryStore.clearPending(context.queryIdTemp);
      queryStore.setResult(envelope.query_id, envelope);
      queryStore.addToHistory(envelope);
      // Remember the originating draft so §13.1 Reopen can round-trip it
      // back into the Query Builder. Envelopes don't carry SQL, so this
      // client-side map is the only place a submitted draft survives.
      queryStore.rememberDraft(envelope.query_id, _draft);
      queryClient.setQueryData(["query", envelope.query_id], envelope);
      queryClient.invalidateQueries({ queryKey: ["simulate", _draft.fingerprint] });
    },

    onError: (err, _draft, context) => {
      if (context) {
        budgetStore.removeReservation(context.queryIdTemp);
        queryStore.clearPending(context.queryIdTemp);
      }
      if (err.error === "BUDGET_EXHAUSTED") {
        budgetStore.setExhausted(true);
        // Refresh budget snapshot so the badge immediately reflects exhaustion.
        apiGet<BudgetResponse>("/v1/budget")
          .then((res) => applyServerSnapshot(res.budget))
          .catch(() => {});
      }
    },
  });
}
