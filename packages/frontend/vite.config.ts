import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "path";

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      "shared/types": path.resolve(__dirname, "../shared/types.ts"),
    },
  },
  server: {
    host: "0.0.0.0",
    port: 5173,
    proxy: {
      "/v1": {
        // BACKEND_URL is set by Docker Compose (http://backend:8000).
        // Falls back to localhost for local non-Docker dev.
        target: process.env.BACKEND_URL ?? process.env.VITE_API_BASE_URL ?? "http://localhost:8000",
        changeOrigin: true,
        ws: true,
      },
    },
  },
});
