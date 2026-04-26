import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiGet } from "../lib/api";
import { useDatasetStore } from "../stores/datasetStore";
import type { DatasetsResponse, DatasetSummary } from "shared/types";

/**
 * Fetch the list of datasets the caller is allowed to see.
 *
 * The list is also mirrored into `useDatasetStore` so non-React consumers
 * (e.g. `getState()` calls from one-off helpers) can read it without going
 * through TanStack Query. The mirror runs in a `useEffect`, NOT in
 * `select`, because `select` is invoked synchronously during render — and
 * triggering a Zustand `set()` from there raises React's "Cannot update a
 * component while rendering a different component" warning. The effect
 * runs after commit, which is the supported time to write external store
 * state.
 */
export function useDatasets() {
  const query = useQuery<DatasetsResponse, Error, DatasetSummary[]>({
    queryKey: ["datasets"],
    queryFn: () => apiGet<DatasetsResponse>("/v1/datasets"),
    staleTime: 10 * 60_000,
    select: (data) => data.datasets,
  });

  useEffect(() => {
    if (query.data) {
      useDatasetStore.getState().setDatasets(query.data);
    }
  }, [query.data]);

  return query;
}
