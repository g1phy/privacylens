import React from "react";
import ReactDOM from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import App from "./App";
import "./index.css";
import { applyTheme, resolveInitialTheme } from "./lib/theme";

// Resolve the theme and write `<html class="dark">` *before* React mounts.
// Doing this after ReactDOM.createRoot would cause a one-frame flash of the
// wrong theme on load for dark-mode users. The themeStore reads back the
// same initial value, so the toggle is already in sync when it first renders.
applyTheme(resolveInitialTheme());

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      staleTime: 30_000,
    },
  },
});

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <App />
    </QueryClientProvider>
  </React.StrictMode>
);
