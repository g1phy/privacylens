import { useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { ThemeToggle } from "../components/common/ThemeToggle";
import { UserMenu } from "../components/common/UserMenu";

// Narrow pair of report downloaders. Intentionally minimal — the reporting
// API is a blob download, not a JSON payload, so the generated api client
// isn't a great fit. A tiny fetch wrapper that passes the same auth headers
// as axios (JWT from localStorage) is clearer than shoehorning blob support
// into the shared client.
function buildUrl(path: string, params: Record<string, string>): string {
  const base =
    import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v) qs.set(k, v);
  }
  const query = qs.toString();
  return `${base}${path}${query ? `?${query}` : ""}`;
}

async function downloadReport(url: string, filename: string): Promise<string | null> {
  const token = localStorage.getItem("privacylens_token");
  const res = await fetch(url, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!res.ok) {
    let message = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      message = body?.message || message;
    } catch {
      /* non-JSON error body — keep the HTTP status */
    }
    return message;
  }
  const blob = await res.blob();
  const href = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = href;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(href);
  return null;
}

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

export function ReportsPage() {
  const [userId, setUserId] = useState("");
  const [datasetId, setDatasetId] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const filenameSafeTs = () =>
    new Date().toISOString().replace(/[:.]/g, "-");

  async function handlePrivacy(format: "csv" | "pdf") {
    setBusy(`privacy-${format}`);
    setError(null);
    const url = buildUrl("/v1/reports/privacy", {
      format,
      user_id: userId,
      dataset_id: datasetId,
      from: from ? new Date(from).toISOString() : "",
      to: to ? new Date(to).toISOString() : "",
    });
    const filename = `privacy-report-${filenameSafeTs()}.${format}`;
    const err = await downloadReport(url, filename);
    if (err) setError(err);
    setBusy(null);
  }

  async function handleAudit(format: "csv" | "pdf") {
    setBusy(`audit-${format}`);
    setError(null);
    const url = buildUrl("/v1/reports/audit", {
      format,
      from: from ? new Date(from).toISOString() : "",
      to: to ? new Date(to).toISOString() : "",
    });
    const filename = `audit-summary-${filenameSafeTs()}.${format}`;
    const err = await downloadReport(url, filename);
    if (err) setError(err);
    setBusy(null);
  }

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
      <main className="max-w-2xl mx-auto px-6 py-6 space-y-6">
        <div>
          <h1 className="text-lg font-semibold text-gray-900 mb-1">Reports</h1>
          <p className="text-sm text-gray-600">
            Export privacy usage and audit activity summaries. CSV and PDF
            artefacts are deterministic: re-running the same window produces
            the same bytes.
          </p>
        </div>

        <section className="bg-white border border-gray-200 rounded p-4 space-y-4">
          <h2 className="text-sm font-medium text-gray-900">Window & scope</h2>
          <div className="grid grid-cols-2 gap-3">
            <label className="text-xs text-gray-700">
              From
              <input
                type="datetime-local"
                value={from}
                onChange={(e) => setFrom(e.target.value)}
                className="mt-1 w-full border border-gray-300 rounded px-2 py-1 text-sm"
              />
            </label>
            <label className="text-xs text-gray-700">
              To
              <input
                type="datetime-local"
                value={to}
                onChange={(e) => setTo(e.target.value)}
                className="mt-1 w-full border border-gray-300 rounded px-2 py-1 text-sm"
              />
            </label>
            <label className="text-xs text-gray-700">
              User ID (admin/auditor only; blank = cross-user)
              <input
                type="text"
                value={userId}
                onChange={(e) => setUserId(e.target.value)}
                placeholder="analyst-alice"
                className="mt-1 w-full border border-gray-300 rounded px-2 py-1 text-sm"
              />
            </label>
            <label className="text-xs text-gray-700">
              Dataset ID
              <input
                type="text"
                value={datasetId}
                onChange={(e) => setDatasetId(e.target.value)}
                placeholder="employees_demo"
                className="mt-1 w-full border border-gray-300 rounded px-2 py-1 text-sm"
              />
            </label>
          </div>
        </section>

        {error && (
          <div className="bg-red-50 border border-red-200 rounded p-3 text-sm text-red-700">
            {error}
          </div>
        )}

        <section className="bg-white border border-gray-200 rounded p-4 space-y-3">
          <h2 className="text-sm font-medium text-gray-900">
            Privacy usage report
          </h2>
          <p className="text-xs text-gray-600">
            Per-dataset ε spend, mechanism breakdown, suppressed rows, attack
            flags, and a bounded list of recent queries.
          </p>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => handlePrivacy("csv")}
              disabled={busy !== null}
              className="px-3 py-1.5 text-xs rounded bg-blue-600 text-white disabled:opacity-50"
            >
              {busy === "privacy-csv" ? "Preparing…" : "Download CSV"}
            </button>
            <button
              type="button"
              onClick={() => handlePrivacy("pdf")}
              disabled={busy !== null}
              className="px-3 py-1.5 text-xs rounded bg-gray-800 text-white disabled:opacity-50"
            >
              {busy === "privacy-pdf" ? "Preparing…" : "Download PDF"}
            </button>
          </div>
        </section>

        <section className="bg-white border border-gray-200 rounded p-4 space-y-3">
          <h2 className="text-sm font-medium text-gray-900">
            Audit activity summary
          </h2>
          <p className="text-xs text-gray-600">
            Tenant-wide activity overview: queries over time, top datasets,
            top users by ε consumption, policy-rejection counts, attack-flag
            breakdowns. Admin / auditor only.
          </p>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => handleAudit("csv")}
              disabled={busy !== null}
              className="px-3 py-1.5 text-xs rounded bg-blue-600 text-white disabled:opacity-50"
            >
              {busy === "audit-csv" ? "Preparing…" : "Download CSV"}
            </button>
            <button
              type="button"
              onClick={() => handleAudit("pdf")}
              disabled={busy !== null}
              className="px-3 py-1.5 text-xs rounded bg-gray-800 text-white disabled:opacity-50"
            >
              {busy === "audit-pdf" ? "Preparing…" : "Download PDF"}
            </button>
          </div>
        </section>
      </main>
    </div>
  );
}
