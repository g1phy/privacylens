import { create } from "zustand";
import type { BudgetWarningEvent, AttackFlag } from "shared/types";

interface AttackAlert {
  flag: AttackFlag;
  queryId: string;
  seenAt: number;
}

interface AlertStore {
  budgetWarnings: BudgetWarningEvent[];
  attackAlerts: AttackAlert[];

  addBudgetWarning: (event: BudgetWarningEvent) => void;
  addAttackFlag: (flag: AttackFlag, queryId: string) => void;
  clearBudgetWarnings: () => void;
}

export const useAlertStore = create<AlertStore>((set) => ({
  budgetWarnings: [],
  attackAlerts: [],

  addBudgetWarning: (event) =>
    set((state) => ({ budgetWarnings: [...state.budgetWarnings, event] })),

  addAttackFlag: (flag, queryId) =>
    set((state) => ({
      attackAlerts: [
        ...state.attackAlerts,
        { flag, queryId, seenAt: Date.now() },
      ],
    })),

  clearBudgetWarnings: () => set({ budgetWarnings: [] }),
}));
