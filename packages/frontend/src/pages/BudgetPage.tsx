import { Link, useLocation } from "react-router-dom";
import { BudgetDashboard } from "../components/budget/BudgetDashboard";
import { ThemeToggle } from "../components/common/ThemeToggle";
import { UserMenu } from "../components/common/UserMenu";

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

export function BudgetPage() {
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
        <ThemeToggle />
        <UserMenu />
      </header>
      <main className="max-w-2xl mx-auto px-6 py-6">
        <h1 className="text-lg font-semibold text-gray-900 mb-6">
          Privacy Budget
        </h1>
        <BudgetDashboard />
      </main>
    </div>
  );
}
