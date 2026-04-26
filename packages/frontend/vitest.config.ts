import { defineConfig } from "vitest/config";
import path from "path";

export default defineConfig({
  test: {
    environment: "jsdom",
    globals: false,
    include: ["tests/**/*.test.{ts,tsx}"],
    alias: {
      "shared/types": path.resolve(__dirname, "../shared/types.ts"),
    },
  },
});
