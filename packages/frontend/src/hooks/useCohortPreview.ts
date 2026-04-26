/**
 * useCohortPreview — POST /v1/queries/preview-cohort.
 *
 * Returns approximate per-group counts given a set of WHERE-clause filters.
 * Used in FilterPanel to warn the user when a group is at risk of suppression.
 * Budget impact is minimal (uses a tiny epsilon allocation on the server side).
 */
import { useQuery } from "@tanstack/react-query";
import { apiPost } from "../lib/api";
import { useBudgetStore } from "../stores/budgetStore";
import type { FilterClause, CohortPreviewResponse } from "shared/types";

interface CohortPreviewRequest {
  dataset_id: string;
  filters: FilterClause[];
  group_by: string[];
}

export function useCohortPreview(
  request: CohortPreviewRequest | null,
  enabled: boolean
) {
  const applyServerSnapshot = useBudgetStore((s) => s.applyServerSnapshot);

  return useQuery<CohortPreviewResponse, Error>({
    queryKey: ["cohort-preview", request],
    queryFn: async () => {
      if (!request) throw new Error("No request");
      const result = await apiPost<CohortPreviewResponse>(
        "/v1/queries/preview-cohort",
        request
      );
      applyServerSnapshot(result.budget_after);
      return result;
    },
    enabled: enabled && request !== null,
    staleTime: 60_000,
    retry: false,
  });
}
