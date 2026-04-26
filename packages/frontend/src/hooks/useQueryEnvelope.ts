/**
 * useQueryEnvelope — fetch the full QueryResultEnvelope for a query_id
 * via GET /v1/queries/{id}.
 *
 * The backend already returns the complete envelope (result + noise metadata
 * + privacy accounting + attack flags + budget snapshot at the time) for
 * past queries, so the Provenance Drawer does NOT need any new endpoint.
 * See backend.md and `app/api/audit.py`.
 */
import { useQuery } from "@tanstack/react-query";
import { apiGet } from "../lib/api";
import type { QueryResultEnvelope } from "shared/types";

export function useQueryEnvelope(queryId: string | null, enabled = true) {
  return useQuery<QueryResultEnvelope, Error>({
    queryKey: ["query-envelope", queryId],
    queryFn: async () => {
      if (!queryId) throw new Error("No query_id");
      return await apiGet<QueryResultEnvelope>(`/v1/queries/${queryId}`);
    },
    enabled: enabled && !!queryId,
    // Past query envelopes are immutable once written — ε can't be
    // "unspent", noise samples stay put. Cache aggressively.
    staleTime: 60 * 60_000,
    retry: false,
  });
}
