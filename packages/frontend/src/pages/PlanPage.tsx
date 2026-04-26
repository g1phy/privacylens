/**
 * PlanPage — houses the Session Budget Planner.
 *
 * Kept as a dedicated route (vs. a panel on the Dashboard) because a plan
 * is a multi-step commit: it's confusing to mix it into the single-query
 * runner. The Budget badge in the nav still reflects the same remaining
 * ε this planner caps against.
 */
import { Link, useLocation } from "react-router-dom";
import { SessionBudgetPlanner } from "../components/query/SessionBudgetPlanner";
import { ThemeToggle } from "../components/common/ThemeToggle";
import { UserMenu } from "../components/common/UserMenu";
import { useBudgetStore } from "../stores/budgetStore";
import { useDatasetStore } from "../stores/datasetStore";

function NavLink({ to, label }: { to: string; label: string }) {
  const { pathname } = useLocation();
  const active = pathname.startsWith(to);
  return (
    <Link
      to={to}
      className={`px-3 py-1.5 text-sm rounded transition-colors ${
        active
          ? "bg-blue-100 text-blue-700 font-medium"
          : "text-gray-600 hover:text-gray-900 hover:bg-gray-100"
      }`}
    >
      {label}
    </Link>
  );
}

function BudgetBadge() {
  const snapshot = useBudgetStore((s) => s.snapshot);
  if (!snapshot) return null;
  const { remaining, total } = snapshot.global;
  return (
    <span className="text-xs font-mono border rounded px-2 py-0.5 text-gray-600 bg-gray-50 border-gray-200">
      {remaining.toFixed(3)}ε / {total}ε
    </span>
  );
}

export function PlanPage() {
  const remaining = useBudgetStore((s) =>
    s.snapshot ? s.snapshot.global.remaining : null
  );
  const defaultDatasetId = useDatasetStore((s) => s.selectedDatasetId);

  return (
    <div className="min-h-screen bg-gray-50">
      <header className="bg-white border-b border-gray-200 px-6 py-3 flex items-center gap-6">
        <span className="font-semibold text-gray-900 text-sm tracking-tight">
          PrivacyLens
        </span>
        <nav className="flex gap-1">
          <NavLink to="/dashboard" label="Dashboard" />
          <NavLink to="/plan" label="Plan" />
          <NavLink to="/budget" label="Budget" />
          <NavLink to="/history" label="History" />
          <NavLink to="/reports" label="Reports" />
        </nav>
        <div className="flex-1" />
        <BudgetBadge />
        <ThemeToggle />
        <UserMenu />
      </header>
      <main className="max-w-screen-lg mx-auto px-6 py-6 space-y-4">
        <h1 className="text-lg font-semibold text-gray-900">Session Plan</h1>
        <SessionBudgetPlanner
          remainingBudget={remaining}
          defaultDatasetId={defaultDatasetId}
        />
      </main>
    </div>
  );
}
