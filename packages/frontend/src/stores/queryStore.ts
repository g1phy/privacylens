import { create } from "zustand";
import type { QueryResultEnvelope, ErrorResponse } from "shared/types";
import type { QueryDraft } from "../types/query-draft";

interface QueryProgress {
  pct: number;
  phase: string;
}

interface QueryStore {
  activeQuery: QueryDraft | null;
  results: Map<string, QueryResultEnvelope>;
  history: QueryResultEnvelope[];
  pendingIds: Set<string>;
  progress: Map<string, QueryProgress>;
  failed: Map<string, ErrorResponse>;
  /**
   * Session-local map from real `query_id` → the `QueryDraft` that produced it.
   * Populated on successful submission and simulation. Used by Reopen
   * (§13.1) to round-trip a result back into the Query Builder — the
   * server's QueryResultEnvelope does not carry SQL, so we have to
   * remember the draft client-side. Audit-sourced rows (loaded cold from
   * `/v1/audit` in a fresh session) have no entry here; the UI disables
   * Reopen for those rows and explains why.
   */
  draftsById: Map<string, QueryDraft>;
  /**
   * §13.1 Reopen signal. `restoredDraft` is the draft the user wants
   * to restore; `restoreSeq` is a monotonically-incrementing counter
   * that lets the QueryBuilder distinguish "same draft restored
   * again" from "already-applied draft". The parent never needs to
   * null it out — the builder just acts on new `restoreSeq` values.
   */
  restoredDraft: QueryDraft | null;
  restoreSeq: number;

  setActiveQuery: (q: QueryDraft | null) => void;
  setPending: (tempId: string) => void;
  clearPending: (tempId: string) => void;
  setResult: (queryId: string, e: QueryResultEnvelope) => void;
  addToHistory: (e: QueryResultEnvelope) => void;
  rememberDraft: (queryId: string, draft: QueryDraft) => void;
  reopenDraft: (draft: QueryDraft) => void;
  setProgress: (queryId: string, pct: number, phase: string) => void;
  setFailed: (queryId: string, err: ErrorResponse) => void;
}

export const useQueryStore = create<QueryStore>((set) => ({
  activeQuery: null,
  results: new Map(),
  history: [],
  pendingIds: new Set(),
  progress: new Map(),
  failed: new Map(),
  draftsById: new Map(),
  restoredDraft: null,
  restoreSeq: 0,

  setActiveQuery: (q) => set({ activeQuery: q }),

  setPending: (tempId) =>
    set((state) => {
      const next = new Set(state.pendingIds);
      next.add(tempId);
      return { pendingIds: next };
    }),

  clearPending: (tempId) =>
    set((state) => {
      const next = new Set(state.pendingIds);
      next.delete(tempId);
      return { pendingIds: next };
    }),

  setResult: (queryId, e) =>
    set((state) => {
      const next = new Map(state.results);
      next.set(queryId, e);
      return { results: next };
    }),

  addToHistory: (e) =>
    set((state) => ({ history: [...state.history, e] })),

  rememberDraft: (queryId, draft) =>
    set((state) => {
      const next = new Map(state.draftsById);
      next.set(queryId, draft);
      return { draftsById: next };
    }),

  reopenDraft: (draft) =>
    set((state) => ({
      activeQuery: draft,
      restoredDraft: draft,
      restoreSeq: state.restoreSeq + 1,
    })),

  setProgress: (queryId, pct, phase) =>
    set((state) => {
      const next = new Map(state.progress);
      next.set(queryId, { pct, phase });
      return { progress: next };
    }),

  setFailed: (queryId, err) =>
    set((state) => {
      const next = new Map(state.failed);
      next.set(queryId, err);
      return { failed: next };
    }),
}));
