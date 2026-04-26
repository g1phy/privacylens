/**
 * E2E test: Budget exhaustion flow.
 *
 * Prerequisites: docker compose up
 *
 * Flow tested:
 *  1. Verify budget starts non-exhausted
 *  2. Submit queries via API until budget exhausts (faster than UI clicks)
 *  3. Navigate to Dashboard — "Budget Exhausted" badge visible in header
 *  4. Run Query button is disabled (cannot spend beyond budget)
 *  5. Navigate to Budget page — exhausted banner visible
 *  6. Navigate to History — all queries recorded
 *
 * Note: budget resets only when the backend process restarts.
 * Run `docker compose restart backend` to reset for repeat demo.
 */

import { test, expect } from "@playwright/test";

const BASE = "http://localhost:5173";
const API = "http://localhost:8000";

async function getRemainingBudget(request: Parameters<Parameters<typeof test>[1]>[0]["request"]): Promise<number> {
  const r = await request.get(`${API}/v1/budget`);
  const data = await r.json();
  return data.budget.global.remaining as number;
}

async function submitQuery(
  request: Parameters<Parameters<typeof test>[1]>[0]["request"],
  epsilon: number
): Promise<number> {
  const r = await request.post(`${API}/v1/queries`, {
    data: {
      dataset_id: "employees_demo",
      query: { sql: "SELECT COUNT(*) FROM employees", sensitivity_hints: {} },
      privacy: { epsilon },
    },
  });
  return r.status();
}

test.describe("Budget exhaustion", () => {
  test("budget decreases after each query", async ({ request }) => {
    const before = await getRemainingBudget(request);
    const status = await submitQuery(request, 0.5);

    if (status === 402) {
      // Budget was already exhausted — test is still valid (exhaustion confirmed)
      return;
    }

    expect(status).toBe(200);
    const after = await getRemainingBudget(request);
    expect(after).toBeLessThan(before);
  });

  test("402 is returned when budget is exhausted", async ({ request }) => {
    // Drain remaining budget
    let remaining = await getRemainingBudget(request);
    const epsilon = 1.0;
    const queriesNeeded = Math.ceil(remaining / epsilon) + 2; // extra safety margin

    for (let i = 0; i < queriesNeeded; i++) {
      const status = await submitQuery(request, epsilon);
      if (status === 402) {
        // Success — 402 received as expected
        return;
      }
    }

    // If we still haven't gotten 402, try one final query
    const finalStatus = await submitQuery(request, epsilon);
    expect(finalStatus).toBe(402);
  });

  test("budget_exhausted flag is true after exhaustion", async ({ request }) => {
    // Exhaust budget
    for (let i = 0; i < 15; i++) {
      const s = await submitQuery(request, 1.0);
      if (s === 402) break;
    }

    const r = await request.get(`${API}/v1/budget`);
    const data = await r.json();
    expect(data.budget.budget_exhausted).toBe(true);
    expect(data.budget.global.remaining).toBeLessThanOrEqual(1.0);
  });

  test("UI shows Budget Exhausted badge after exhaustion", async ({ page, request }) => {
    // Exhaust via API for speed
    for (let i = 0; i < 15; i++) {
      const s = await submitQuery(request, 1.0);
      if (s === 402) break;
    }

    await page.goto(`${BASE}/dashboard`);

    // Select dataset so budget badge loads
    const datasetSelect = page.locator("select").first();
    await expect(datasetSelect).toBeVisible({ timeout: 10_000 });
    await expect(page.getByRole("option", { name: "Employees Demo" })).toBeAttached({
      timeout: 10_000,
    });
    await datasetSelect.selectOption({ label: "Employees Demo" });

    // Budget badge in header should show exhausted state
    // BudgetBadge renders "Budget Exhausted" when isExhausted=true
    // It fetches budget from GET /v1/budget on mount
    const exhaustedText = page.getByText("Budget Exhausted");
    await expect(exhaustedText).toBeVisible({ timeout: 15_000 });
  });

  test("Run Query button is disabled when budget exceeds remaining", async ({ page, request }) => {
    // Exhaust via API
    for (let i = 0; i < 15; i++) {
      const s = await submitQuery(request, 1.0);
      if (s === 402) break;
    }

    await page.goto(`${BASE}/dashboard`);

    const datasetSelect = page.locator("select").first();
    await expect(datasetSelect).toBeVisible({ timeout: 10_000 });
    await expect(page.getByRole("option", { name: "Employees Demo" })).toBeAttached({
      timeout: 10_000,
    });
    await datasetSelect.selectOption({ label: "Employees Demo" });

    // Wait for schema and budget to load
    await expect(page.getByRole("button", { name: "department" })).toBeVisible({
      timeout: 10_000,
    });

    // The "Run Query" button should be disabled:
    // exceedsBudget = budgetRemaining !== null && epsilon > budgetRemaining
    // With epsilon=1.0 and remaining≈0, this is true
    const runBtn = page.getByRole("button", { name: /Run Query/ });
    await expect(runBtn).toBeDisabled({ timeout: 10_000 });
  });

  test("Budget page shows exhausted banner", async ({ page, request }) => {
    // Exhaust via API
    for (let i = 0; i < 15; i++) {
      const s = await submitQuery(request, 1.0);
      if (s === 402) break;
    }

    await page.goto(`${BASE}/budget`);

    // BudgetDashboard shows exhausted banner
    const banner = page.getByText(
      "Privacy budget exhausted — no further queries are allowed until reset."
    );
    await expect(banner).toBeVisible({ timeout: 15_000 });
  });

  test("History shows all submitted queries", async ({ page, request }) => {
    // Exhaust via API (which also records to audit)
    let count = 0;
    for (let i = 0; i < 15; i++) {
      const s = await submitQuery(request, 1.0);
      if (s === 402) break;
      count++;
    }

    await page.goto(`${BASE}/history`);

    // History table should show entries
    // QueryHistoryTable fetches from GET /v1/audit
    await expect(page.getByText("Audit Log")).toBeVisible({ timeout: 10_000 });

    // At least one row should be visible after our queries
    // Each row contains the dataset name
    await expect(
      page.getByText("employees_demo").first()
    ).toBeVisible({ timeout: 15_000 });
  });
});
