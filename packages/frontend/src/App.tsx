import { BrowserRouter, Route, Routes, Navigate } from "react-router-dom";
import { DashboardPage } from "./pages/DashboardPage";
import { BudgetPage } from "./pages/BudgetPage";
import { HistoryPage } from "./pages/HistoryPage";
import { ReportsPage } from "./pages/ReportsPage";
import { PlanPage } from "./pages/PlanPage";
import { LoginPage } from "./pages/LoginPage";
import { AdminUsersPage } from "./pages/AdminUsersPage";
import { AdminDatasetWizardPage } from "./pages/AdminDatasetWizardPage";
import { ProtectedRoute } from "./components/common/ProtectedRoute";
import { AdminOnlyRoute } from "./components/common/AdminOnlyRoute";
import { useWsConnection } from "./hooks/useWsConnection";

function AppRoutes() {
  // Start WebSocket hub once — wires all store updates for the session lifetime.
  // Safe to call before login because the hub no-ops without a token.
  useWsConnection();

  return (
    <Routes>
      {/* Public route — visible while logged out. */}
      <Route path="/login" element={<LoginPage />} />

      {/* Everything else requires authentication. */}
      <Route element={<ProtectedRoute />}>
        <Route path="/" element={<Navigate to="/dashboard" replace />} />
        <Route path="/dashboard" element={<DashboardPage />} />
        <Route path="/plan" element={<PlanPage />} />
        <Route path="/budget" element={<BudgetPage />} />
        <Route path="/history" element={<HistoryPage />} />
        <Route path="/reports" element={<ReportsPage />} />

        {/* Admin-only surfaces — Phase B. The AdminOnlyRoute guard
            redirects authenticated non-admins back to /dashboard so
            they don't land on a 404 or a confusing login form. */}
        <Route element={<AdminOnlyRoute />}>
          <Route path="/admin/users" element={<AdminUsersPage />} />
          <Route
            path="/admin/datasets/new"
            element={<AdminDatasetWizardPage />}
          />
        </Route>
      </Route>
    </Routes>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <AppRoutes />
    </BrowserRouter>
  );
}
