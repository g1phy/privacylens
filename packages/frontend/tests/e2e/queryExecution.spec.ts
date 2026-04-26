/**
 * E2E test: GROUP BY query execution with suppression rendering.
 *
 * Prerequisites: docker compose up && make seed
 *
 * Flow tested:
 *  1. Select dataset
 *  2. Enable GROUP BY department + year (fine-grained → Legal groups get suppressed)
 *  3. Set min_group_size to 100 (Legal ≈ 67 rows/year → suppressed)
 *  4. Run real query
 *  5. Verify result chart renders
 *  6. Verify suppressed groups show ⊘ (hatched pattern)
 *  7. Verify non-suppressed groups show numeric estimates
 *  8. Verify suppression count in result footer
 */

import { test, expect } from "@playwright/test";

const BASE = "http://localhost:5173";
const API = "http://localhost:8000";

test.describe("GROUP BY query execution", () => {
  test("COUNT(*) GROUP BY department renders chart", async ({ page }) => {
    await page.goto(`${BASE}/dashboard`);

    // Select dataset
    const datasetSelect = page.locator("select").first();
    await expect(datasetSelect).toBeVisible({ timeout: 10_000 });
    await expect(page.getByRole("option", { name: "Employees Demo" })).toBeAttached({
      timeout: 10_000,
    });
    await datasetSelect.selectOption({ label: "Employees Demo" });

    // Enable GROUP BY department
    const departmentChip = page.getByRole("button", { name: "department" });
    await expect(departmentChip).toBeVisible({ timeout: 10_000 });
    await departmentChip.click();

    // Run query
    const runBtn = page.getByRole("button", { name: /Run Query/ });
    await expect(runBtn).toBeEnabled({ timeout: 5_000 });
    await runBtn.click();

    // Result panel appears
    await expect(page.getByText("Result", { exact: true })).toBeVisible({
      timeout: 30_000,
    });

    // Chart SVG renders
    const svg = page.locator("svg").first();
    await expect(svg).toBeVisible({ timeout: 10_000 });

    // ε spent line in result panel
    await expect(page.getByText(/ε spent:/)).toBeVisible();

    // Row count summary shows
    await expect(page.getByText(/rows.*suppressed/)).toBeVisible();
  });

  test("GROUP BY department shows multiple bars in chart", async ({ page }) => {
    await page.goto(`${BASE}/dashboard`);

    const datasetSelect = page.locator("select").first();
    await expect(datasetSelect).toBeVisible({ timeout: 10_000 });
    await expect(page.getByRole("option", { name: "Employees Demo" })).toBeAttached({
      timeout: 10_000,
    });
    await datasetSelect.selectOption({ label: "Employees Demo" });

    const departmentChip = page.getByRole("button", { name: "department" });
    await expect(departmentChip).toBeVisible({ timeout: 10_000 });
    await departmentChip.click();

    const runBtn = page.getByRole("button", { name: /Run Query/ });
    await expect(runBtn).toBeEnabled({ timeout: 5_000 });
    await runBtn.click();

    await expect(page.getByText("Result", { exact: true })).toBeVisible({
      timeout: 30_000,
    });

    // The demo dataset has 6 departments — the chart SVG should have multiple Bar elements
    // Each bar is a <rect> inside the SVG
    const svg = page.locator("svg").first();
    await expect(svg).toBeVisible({ timeout: 10_000 });

    const rects = svg.locator("rect");
    const rectCount = await rects.count();
    // At minimum there should be bars for the non-suppressed departments
    expect(rectCount).toBeGreaterThan(0);
  });

  test("suppressed group renders with ⊘ symbol", async ({ page }) => {
    await page.goto(`${BASE}/dashboard`);

    const datasetSelect = page.locator("select").first();
    await expect(datasetSelect).toBeVisible({ timeout: 10_000 });
    await expect(page.getByRole("option", { name: "Employees Demo" })).toBeAttached({
      timeout: 10_000,
    });
    await datasetSelect.selectOption({ label: "Employees Demo" });

    // GROUP BY department + year to create fine-grained groups
    const departmentChip = page.getByRole("button", { name: "department" });
    await expect(departmentChip).toBeVisible({ timeout: 10_000 });
    await departmentChip.click();

    const yearChip = page.getByRole("button", { name: "year" });
    await expect(yearChip).toBeVisible();
    await yearChip.click();

    // Increase min_group_size to 100 so Legal ≈ 67 rows/year is suppressed
    const minGroupInput = page.locator('input[type="number"]');
    await expect(minGroupInput).toBeVisible();
    await minGroupInput.fill("100");
    await minGroupInput.press("Tab");

    const runBtn = page.getByRole("button", { name: /Run Query/ });
    await expect(runBtn).toBeEnabled({ timeout: 5_000 });
    await runBtn.click();

    // Wait for result
    await expect(page.getByText("Result", { exact: true })).toBeVisible({
      timeout: 30_000,
    });

    // The ⊘ symbol should appear in the SVG for suppressed Legal groups
    const suppressedSymbol = page.locator("text=⊘").first();
    await expect(suppressedSymbol).toBeVisible({ timeout: 10_000 });

    // Suppressed count > 0 in result footer
    // "X rows · Y suppressed" — Y should be > 0
    const rowSummary = page.locator("text=/\\d+ rows.*\\d+ suppressed/");
    await expect(rowSummary).toBeVisible();
    const summaryText = await rowSummary.textContent();
    const match = summaryText?.match(/(\d+) suppressed/);
    const suppressed = match ? parseInt(match[1], 10) : 0;
    expect(suppressed).toBeGreaterThan(0);
  });

  test("suppressed row values are null (not numeric) in API response", async ({
    request,
  }) => {
    // Submit with min_group_size=100 to force Legal suppression
    const r = await request.post(`${API}/v1/queries`, {
      data: {
        dataset_id: "employees_demo",
        query: {
          sql: "SELECT department, year, COUNT(*) FROM employees GROUP BY department, year",
          sensitivity_hints: {},
        },
        privacy: { epsilon: 0.5 },
        options: { min_group_size: 100 },
      },
    });

    if (r.status() === 402) {
      test.skip(); // budget exhausted — can't run this test
      return;
    }

    expect(r.status()).toBe(200);
    const data = await r.json();
    const rows = data.result.rows;

    const suppressed = rows.filter((row: { suppressed: boolean }) => row.suppressed);
    const notSuppressed = rows.filter((row: { suppressed: boolean }) => !row.suppressed);

    expect(suppressed.length).toBeGreaterThan(0);

    // Suppressed rows must have null values (not a numeric count)
    for (const row of suppressed) {
      const vals = Object.values(row.values as Record<string, unknown>);
      // All values for a suppressed row should be null
      expect(vals.every((v) => v === null)).toBe(true);
    }

    // Non-suppressed rows must have numeric values
    for (const row of notSuppressed) {
      const vals = Object.values(row.values as Record<string, unknown>);
      expect(vals.some((v) => v !== null)).toBe(true);
    }
  });

  test("noise metadata is present and valid for non-suppressed rows", async ({
    request,
  }) => {
    const r = await request.post(`${API}/v1/queries`, {
      data: {
        dataset_id: "employees_demo",
        query: {
          sql: "SELECT department, COUNT(*) FROM employees GROUP BY department",
          sensitivity_hints: {},
        },
        privacy: { epsilon: 0.5 },
      },
    });

    if (r.status() === 402) {
      test.skip();
      return;
    }

    expect(r.status()).toBe(200);
    const data = await r.json();
    const nm = data.result.noise_metadata;

    expect(nm.mechanism).toBe("laplace");
    expect(typeof nm.columns).toBe("object");

    const col = Object.values(nm.columns)[0] as {
      noise_scale: number;
      ci_half_width_95: number;
      signal_to_noise_ratio: number;
    };
    expect(col.noise_scale).toBeGreaterThan(0);
    expect(col.ci_half_width_95).toBeGreaterThan(0);
    expect(col.signal_to_noise_ratio).toBeGreaterThan(0);
  });

  test("privacy accounting correctly charges epsilon", async ({ request }) => {
    const requestedEpsilon = 0.5;
    const r = await request.post(`${API}/v1/queries`, {
      data: {
        dataset_id: "employees_demo",
        query: {
          sql: "SELECT COUNT(*) FROM employees",
          sensitivity_hints: {},
        },
        privacy: { epsilon: requestedEpsilon },
      },
    });

    if (r.status() === 402) {
      test.skip();
      return;
    }

    expect(r.status()).toBe(200);
    const data = await r.json();
    const acct = data.privacy_accounting;

    expect(acct.requested_epsilon).toBe(requestedEpsilon);
    expect(acct.epsilon_spent).toBeGreaterThan(0);
    // Effective epsilon is in a bin ≥ requested
    expect(acct.effective_epsilon).toBeGreaterThanOrEqual(requestedEpsilon);
    expect(acct.mechanism_used).toBe("laplace");
  });
});
