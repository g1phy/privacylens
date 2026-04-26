import { create } from "zustand";
import type { DatasetSummary, DatasetSchemaResponse } from "shared/types";

interface DatasetStore {
  datasets: DatasetSummary[];
  selectedDatasetId: string | null;
  schemas: Map<string, DatasetSchemaResponse>;

  setDatasets: (d: DatasetSummary[]) => void;
  selectDataset: (id: string) => void;
  setSchema: (id: string, s: DatasetSchemaResponse) => void;
  activeSchema: () => DatasetSchemaResponse | null;
}

export const useDatasetStore = create<DatasetStore>((set, get) => ({
  datasets: [],
  selectedDatasetId: null,
  schemas: new Map(),

  setDatasets: (d) => set({ datasets: d }),

  selectDataset: (id) => set({ selectedDatasetId: id }),

  setSchema: (id, s) =>
    set((state) => {
      const next = new Map(state.schemas);
      next.set(id, s);
      return { schemas: next };
    }),

  activeSchema: () => {
    const { selectedDatasetId, schemas } = get();
    if (!selectedDatasetId) return null;
    return schemas.get(selectedDatasetId) ?? null;
  },
}));
