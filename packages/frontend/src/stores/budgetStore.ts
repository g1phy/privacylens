import { create } from "zustand";
import type { BudgetSnapshot } from "shared/types";

interface Reservation {
  epsilon: number;
}

interface BudgetStore {
  snapshot: BudgetSnapshot | null;
  reservations: Map<string, Reservation>;
  isExhausted: boolean;

  applyServerSnapshot: (s: BudgetSnapshot) => void;
  addReservation: (queryIdTemp: string, epsilon: number) => void;
  removeReservation: (queryIdTemp: string) => void;
  setExhausted: (v: boolean) => void;
  getEffectiveRemaining: () => number;
}

export const useBudgetStore = create<BudgetStore>((set, get) => ({
  snapshot: null,
  reservations: new Map(),
  isExhausted: false,

  applyServerSnapshot: (s) => set({ snapshot: s, isExhausted: s.budget_exhausted }),

  addReservation: (id, epsilon) =>
    set((state) => {
      const next = new Map(state.reservations);
      next.set(id, { epsilon });
      return { reservations: next };
    }),

  removeReservation: (id) =>
    set((state) => {
      const next = new Map(state.reservations);
      next.delete(id);
      return { reservations: next };
    }),

  setExhausted: (v) => set({ isExhausted: v }),

  getEffectiveRemaining: () => {
    const { snapshot } = get();
    if (!snapshot) return 0;
    return snapshot.global.remaining;
  },
}));
