/**
 * useWsConnection — starts the WebSocket hub and wires all store updates.
 *
 * Call once at app root. Dispatches:
 *   budget_update       → budgetStore.applyServerSnapshot
 *   budget_warning      → alertStore.addBudgetWarning
 *   budget_exhausted    → budgetStore.setExhausted(true)
 *   query_progress      → queryStore.setProgress
 *   query_completed     → queryStore.setResult + addToHistory + budgetStore
 *   query_failed        → queryStore.setFailed
 *   query_rejected      → queryStore.setFailed
 *   attack_flag_raised  → alertStore.addAttackFlag
 */
import { useEffect } from "react";
import { wsHub } from "../lib/websocketHub";
import { useBudgetStore } from "../stores/budgetStore";
import { useQueryStore } from "../stores/queryStore";
import { useAlertStore } from "../stores/alertStore";
import type {
  BudgetUpdateEvent,
  BudgetWarningEvent,
  BudgetExhaustedEvent,
  QueryProgressEvent,
  QueryCompletedEvent,
  QueryFailedEvent,
  QueryRejectedEvent,
  AttackFlagRaisedEvent,
} from "shared/types";

export function useWsConnection(): void {
  const applyServerSnapshot = useBudgetStore((s) => s.applyServerSnapshot);
  const setExhausted = useBudgetStore((s) => s.setExhausted);
  const setProgress = useQueryStore((s) => s.setProgress);
  const setResult = useQueryStore((s) => s.setResult);
  const addToHistory = useQueryStore((s) => s.addToHistory);
  const setFailed = useQueryStore((s) => s.setFailed);
  const addBudgetWarning = useAlertStore((s) => s.addBudgetWarning);
  const addAttackFlag = useAlertStore((s) => s.addAttackFlag);

  useEffect(() => {
    wsHub.connect();

    const unsubs = [
      wsHub.on("budget_update", (e) => {
        const ev = e as unknown as BudgetUpdateEvent;
        applyServerSnapshot(ev.budget);
      }),
      wsHub.on("budget_warning", (e) => {
        addBudgetWarning(e as unknown as BudgetWarningEvent);
      }),
      wsHub.on("budget_exhausted", (_e) => {
        void (_e as unknown as BudgetExhaustedEvent);
        setExhausted(true);
      }),
      wsHub.on("query_progress", (e) => {
        const ev = e as unknown as QueryProgressEvent;
        setProgress(ev.query_id, ev.progress_pct, ev.phase);
      }),
      wsHub.on("query_completed", (e) => {
        const ev = e as unknown as QueryCompletedEvent;
        setResult(ev.query_id, ev.result);
        addToHistory(ev.result);
        applyServerSnapshot(ev.result.budget);
        for (const flag of ev.result.attack_flags) {
          addAttackFlag(flag, ev.query_id);
        }
      }),
      wsHub.on("query_failed", (e) => {
        const ev = e as unknown as QueryFailedEvent;
        setFailed(ev.query_id, ev.error);
      }),
      wsHub.on("query_rejected", (e) => {
        const ev = e as unknown as QueryRejectedEvent;
        setFailed(ev.query_id, ev.error);
      }),
      wsHub.on("attack_flag_raised", (e) => {
        const ev = e as unknown as AttackFlagRaisedEvent;
        addAttackFlag(ev.flag, ev.query_id);
      }),
    ];

    return () => {
      unsubs.forEach((unsub) => unsub());
    };
    // Store methods are stable references from Zustand — safe to omit from deps
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
}
