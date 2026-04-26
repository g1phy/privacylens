/**
 * useWhatIfGrid — §13.4 What-If Console data plumbing.
 *
 * Fires one `POST /v1/queries/simulate` per grid cell via
 * `useQueries`, in parallel. All simulations are ε = 0 spend on the
 * server (that's what `/simulate` means), so fanning out 10 requests
 * is free in terms of the privacy budget. The TanStack Query cache
 * keyed by `(fingerprint, mechanism)` means repeated opens of the
 * drawer hit cache for every cell.
 *
 * The hook is a thin orchestrator over the pure helpers in
 * `lib/whatIf.ts`: it doesn't decide rankings, badges, or messages.
 * It just turns a `QueryDraft` + baseline envelope into an array of
 * `WhatIfCell` suitable for the drawer to render.
 */
import { useMemo } from "react";
import { useQueries } from "@tanstack/react-query";
import { apiPost } from "../lib/api";
import { buildQueryPayload } from "../lib/queryDraft";
import {
  buildVariantGrid,
  metricsFromEnvelope,
  rankCells,
  summariseGrid,
  variantDraft,
  variantKey,
  type WhatIfCell,
  type WhatIfSummary,
} from "../lib/whatIf";
import type { QueryDraft } from "../types/query-draft";
import type { QueryResultEnvelope } from "shared/types";

export interface UseWhatIfGridResult {
  cells: WhatIfCell[];
  /** Drafts keyed by variant key — the drawer routes the Reopen action through these. */
  variantDraftByKey: Map<string, QueryDraft>;
  summary: WhatIfSummary;
  isLoading: boolean;
}

export function useWhatIfGrid(
  baseline: QueryDraft | null,
  baselineEnvelope: QueryResultEnvelope | null,
  enabled: boolean
): UseWhatIfGridResult {
  // Stable variant list + variant drafts. Memoised so the `useQueries`
  // call below sees identical query keys across re-renders — otherwise
  // every parent render would churn the cache.
  const variants = useMemo(() => buildVariantGrid(), []);

  const variantDraftByKey = useMemo(() => {
    const map = new Map<string, QueryDraft>();
    if (!baseline) return map;
    for (const v of variants) {
      map.set(variantKey(v), variantDraft(baseline, v));
    }
    return map;
  }, [baseline, variants]);

  // Fan out one TanStack Query per cell. We deliberately DON'T reuse
  // `useSimulateQuery` here because it calls `rememberDraft` on
  // success, which would pollute the session-local draft map with 10
  // counterfactual drafts per opened drawer. What-If cells are
  // ephemeral — the analyst never promotes them via that map.
  const shouldFire = enabled && !!baseline && baseline.isValid;

  const results = useQueries({
    queries: variants.map((v) => {
      const key = variantKey(v);
      const draft = variantDraftByKey.get(key) ?? null;
      return {
        queryKey: ["what-if", draft?.fingerprint ?? "none", v.mechanism, v.epsilon],
        queryFn: async () => {
          if (!draft) throw new Error("No draft for variant");
          return await apiPost<QueryResultEnvelope>(
            "/v1/queries/simulate",
            buildQueryPayload(draft)
          );
        },
        enabled: shouldFire && !!draft,
        staleTime: 5 * 60_000,
        retry: false,
      };
    }),
  });

  const cells = useMemo<WhatIfCell[]>(() => {
    const raw: WhatIfCell[] = variants.map((v, i) => {
      const r = results[i];
      const key = variantKey(v);
      if (!shouldFire) {
        return { variant: v, key, status: "pending", metrics: null };
      }
      if (r.isPending || r.isFetching) {
        return { variant: v, key, status: "pending", metrics: null };
      }
      if (r.isError || !r.data) {
        return {
          variant: v,
          key,
          status: "error",
          metrics: null,
          errorMessage:
            r.error instanceof Error
              ? r.error.message
              : "Simulation failed — backend rejected this (ε, mechanism) combination.",
        };
      }
      const m = metricsFromEnvelope(r.data);
      return {
        variant: v,
        key,
        status: "ready" as const,
        metrics: m,
        warning: m?.noiseDominated ? "noise-dominated" : null,
      };
    });

    // Baseline identity for ranking: prefer the envelope's
    // `mechanism_used` over the draft's mechanism (which might be
    // "auto"), so the badge lands on the cell that actually mirrors
    // the recorded result.
    const mech = baselineEnvelope?.privacy_accounting.mechanism_used;
    const baselineEps =
      baselineEnvelope?.privacy_accounting.effective_epsilon ??
      baseline?.epsilon ??
      0;

    if (!mech) return raw;
    return rankCells(raw, { epsilon: baselineEps, mechanism: mech });
  }, [results, variants, shouldFire, baseline, baselineEnvelope]);

  const summary = useMemo<WhatIfSummary>(() => {
    const mech = baselineEnvelope?.privacy_accounting.mechanism_used;
    const baselineEps =
      baselineEnvelope?.privacy_accounting.effective_epsilon ??
      baseline?.epsilon ??
      0;
    if (!mech) {
      return {
        baselineKey: null,
        bestKey: null,
        headline: "Counterfactual ε × mechanism grid",
        detail: "",
      };
    }
    return summariseGrid(cells, { epsilon: baselineEps, mechanism: mech });
  }, [cells, baseline, baselineEnvelope]);

  const isLoading = shouldFire && results.some((r) => r.isPending || r.isFetching);

  return { cells, variantDraftByKey, summary, isLoading };
}
