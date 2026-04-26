import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiGet } from "../lib/api";
import { useDatasetStore } from "../stores/datasetStore";
import type { DatasetSchemaResponse } from "shared/types";

/**
 * Fetch a dataset's schema and mirror it into `useDatasetStore` so that
 * `activeSchema()` is non-empty before TanStack Query has had a chance to
 * re-fetch (e.g. on a dataset switch).
 *
 * The store write happens in a `useEffect`, NOT in TanStack Query's
 * `select`. `select` runs synchronously during render and a Zustand
 * setter from there triggers React's "Cannot update a component while
 * rendering a different component" warning, because any other component
 * subscribed to the store gets re-rendered mid-flight.
 */
export function useDatasetSchema(datasetId: string | null) {
  const query = useQuery<DatasetSchemaResponse>({
    queryKey: ["schema", datasetId],
    queryFn: () => apiGet<DatasetSchemaResponse>(`/v1/datasets/${datasetId}/schema`),
    enabled: !!datasetId,
    staleTime: 30 * 60_000,
  });

  useEffect(() => {
    if (datasetId && query.data) {
      useDatasetStore.getState().setSchema(datasetId, query.data);
    }
  }, [datasetId, query.data]);

  return query;
}
