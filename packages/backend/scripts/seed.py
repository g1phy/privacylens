#!/usr/bin/env python3
"""
Demo seed script — run after docker-compose up.

Usage (from repo root):
    make seed
  or directly:
    cd packages/backend && python scripts/seed.py

What it does:
  1. Verifies the demo Parquet file exists (generates it if missing).
  2. Waits for the backend to become healthy.
  3. Runs a set of demo queries to populate the audit/history log:
     - A baseline COUNT(*) query (no WHERE)
     - A GROUP BY department query
     - A WHERE-filtered query (triggers differencing detection in audit)
     - An AVG(salary) GROUP BY department query
  4. Runs a simulation for the defense demo.
  5. Prints the demo walkthrough guide.

The budget starts at 10ε and these seed queries consume ~3.5ε total,
leaving plenty for the live thesis defense demo (~6.5ε remaining).
"""
from __future__ import annotations

import pathlib
import subprocess
import sys
import time

import httpx

# ─── Config ───────────────────────────────────────────────────────────────────

BACKEND_URL = "http://localhost:8000"
DATA_DIR = pathlib.Path(__file__).parent.parent.parent.parent / "data"
PARQUET_FILE = DATA_DIR / "employees_demo.parquet"
GENERATE_SCRIPT = DATA_DIR / "generate_demo.py"

TIMEOUT = httpx.Timeout(30.0)
MAX_WAIT_SECS = 60


# ─── Step 1: ensure parquet file ──────────────────────────────────────────────


def ensure_data() -> None:
    if PARQUET_FILE.exists():
        print(f"✓ Demo data exists: {PARQUET_FILE}")
        return
    print(f"→ Parquet not found — generating {PARQUET_FILE} ...")
    result = subprocess.run(
        [sys.executable, str(GENERATE_SCRIPT)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print("  STDOUT:", result.stdout)
        print("  STDERR:", result.stderr)
        sys.exit(f"❌ generate_demo.py failed (exit {result.returncode})")
    print("✓ Demo data generated.")


# ─── Step 2: wait for backend health ──────────────────────────────────────────


def wait_for_backend() -> None:
    print(f"→ Waiting for backend at {BACKEND_URL} ...")
    deadline = time.time() + MAX_WAIT_SECS
    while time.time() < deadline:
        try:
            r = httpx.get(f"{BACKEND_URL}/v1/health", timeout=TIMEOUT)
            if r.status_code == 200 and r.json().get("status") == "ok":
                print("✓ Backend is healthy.")
                return
        except Exception:
            pass
        time.sleep(2)
    sys.exit(f"❌ Backend did not become healthy within {MAX_WAIT_SECS}s.\n"
             "   Run: docker compose up -d  (or docker-compose up -d)")


# ─── Step 3: seed demo queries ────────────────────────────────────────────────


def post_query(client: httpx.Client, sql: str, epsilon: float = 0.5, hints: dict | None = None) -> dict:
    payload = {
        "dataset_id": "employees_demo",
        "query": {"sql": sql, "sensitivity_hints": hints or {}},
        "privacy": {"epsilon": epsilon},
    }
    r = client.post(f"{BACKEND_URL}/v1/queries", json=payload, timeout=TIMEOUT)
    if r.status_code == 402:
        print(f"  ⚠ Budget exhausted — skipping remaining seed queries")
        return {}
    if r.status_code != 200:
        print(f"  ⚠ Query failed ({r.status_code}): {r.text[:200]}")
        return {}
    return r.json()


def post_simulate(client: httpx.Client, sql: str, epsilon: float = 0.5) -> dict:
    payload = {
        "dataset_id": "employees_demo",
        "query": {"sql": sql, "sensitivity_hints": {}},
        "privacy": {"epsilon": epsilon},
    }
    r = client.post(f"{BACKEND_URL}/v1/queries/simulate", json=payload, timeout=TIMEOUT)
    if r.status_code != 200:
        print(f"  ⚠ Simulate failed ({r.status_code})")
        return {}
    return r.json()


def seed_demo_queries() -> None:
    print("→ Seeding demo queries into audit log ...")

    with httpx.Client() as client:
        # Check current budget
        snap = client.get(f"{BACKEND_URL}/v1/budget", timeout=TIMEOUT).json()
        remaining = snap["budget"]["global"]["remaining"]
        print(f"  Budget: {remaining:.3f}ε remaining (total 10ε)")

        if snap["budget"]["budget_exhausted"]:
            print("  ⚠ Budget already exhausted. Restart backend to reset.")
            return

        # Q1: Baseline COUNT(*) — ungrouped (establishes no-WHERE history)
        print("  → Q1: COUNT(*) ungrouped ...")
        r1 = post_query(client, "SELECT COUNT(*) FROM employees", epsilon=0.5)
        if r1:
            print(f"     ✓ query_id={r1['query_id'][:8]}…  ε_spent={r1['privacy_accounting']['epsilon_spent']:.4f}")

        # Q2: GROUP BY department — shows suppression of Legal
        print("  → Q2: COUNT(*) GROUP BY department ...")
        r2 = post_query(
            client,
            "SELECT department, COUNT(*) FROM employees GROUP BY department",
            epsilon=0.5,
        )
        if r2 and r2.get("result"):
            suppressed = r2["result"]["suppressed_row_count"]
            print(f"     ✓ query_id={r2['query_id'][:8]}…  suppressed_rows={suppressed}")

        # Q3: WHERE filter — triggers differencing detection against Q1
        print("  → Q3: COUNT(*) WHERE department='Engineering' (triggers attack detection) ...")
        r3 = post_query(
            client,
            "SELECT COUNT(*) FROM employees WHERE department = 'Engineering'",
            epsilon=0.5,
        )
        if r3:
            flags = r3.get("attack_flags", [])
            flag_str = f"⚠ {flags[0]['type']} flag!" if flags else "no flags"
            print(f"     ✓ query_id={r3['query_id'][:8]}…  {flag_str}")

        # Q4: AVG(salary) — demonstrates continuous aggregation
        print("  → Q4: AVG(salary) GROUP BY department ...")
        r4 = post_query(
            client,
            "SELECT department, AVG(salary) FROM employees GROUP BY department",
            epsilon=1.0,
            hints={"salary": {"min": 35000, "max": 220000}},
        )
        if r4:
            print(f"     ✓ query_id={r4['query_id'][:8]}…")

        # Simulation (for cache warm-up — demo can show "free" cache hit)
        print("  → SIM: Simulate COUNT(*) (warms cache for demo) ...")
        sim = post_simulate(client, "SELECT COUNT(*) FROM employees", epsilon=0.5)
        if sim:
            cached_str = "(from cache)" if sim.get("cached") else "(cache miss)"
            print(f"     ✓ simulation complete {cached_str}")

        # Final budget snapshot
        snap2 = client.get(f"{BACKEND_URL}/v1/budget", timeout=TIMEOUT).json()
        remaining2 = snap2["budget"]["global"]["remaining"]
        consumed = snap2["budget"]["global"]["consumed"]
        print(f"\n  Budget after seeding: {remaining2:.3f}ε remaining ({consumed:.3f}ε consumed)")

    # Verify audit has entries
    with httpx.Client() as client:
        audit = client.get(f"{BACKEND_URL}/v1/audit", timeout=TIMEOUT).json()
        print(f"  Audit log: {audit['total']} entries")


# ─── Step 4: print demo guide ─────────────────────────────────────────────────


DEMO_GUIDE = """
╔══════════════════════════════════════════════════════════════════════════════╗
║           PrivacyLens — 10-Minute Thesis Defense Demo Walkthrough           ║
╚══════════════════════════════════════════════════════════════════════════════╝

Open the app at: http://localhost:5173

── Segment 1 (2 min): Simulation Flow ──────────────────────────────────────────
 1. Go to Dashboard (http://localhost:5173/dashboard)
 2. "Employees Demo" is pre-selected. Click "department" in Group By.
 3. Click [Simulate (free)] — preview appears with amber border
    • Show CI error bars (68% orange, 95% red)
    • Show suppressed Legal group (⊘ hatched bar)
    • Show SNR badge (noise level indicator)
 4. Click [Confirm & Run −0.50ε] — real query runs
    • Budget badge updates in top-right
    • History shows the new entry

── Segment 2 (2 min): AVG(salary) Grouped Query ────────────────────────────────
 1. Change Aggregation to AVG, Column to salary
 2. Click department in Group By
 3. Click [Run Query −1.00ε]
    • Show noisy salary estimates per department
    • Point to CI bars — uncertainty is DP noise, not sampling error

── Segment 3 (2 min): Attack Detection ─────────────────────────────────────────
 1. Run COUNT(*) with no Group By (remove department from Group By)
    → This is already seeded as Q1 in the audit log
 2. Go to History (http://localhost:5173/history)
    • Click the Q3 entry (WHERE department='Engineering')
    • Right panel shows "differencing" attack flag (⚠ warning)
    • Explain: attacker tried to infer individual data by differencing

── Segment 4 (2 min): Budget Dashboard ─────────────────────────────────────────
 1. Go to Budget (http://localhost:5173/budget)
    • Stacked bar: gray=consumed, green=remaining
    • Counts queries consuming budget over time
 2. Run several more queries until budget approaches zero
    • Banner turns amber/red as remaining ε decreases
 3. When exhausted: "Budget Exhausted" banner appears
    • Run Query button is disabled
    • Explains privacy guarantee: analyst cannot run unlimited queries

── Segment 5 (2 min): Audit / History ──────────────────────────────────────────
 1. Go to History (http://localhost:5173/history)
    • Show the full audit table (all 4 seeded queries)
    • Click each entry to see: query_id, dataset, ε spent, attack flags
    • Demonstrate immutable audit trail

══════════════════════════════════════════════════════════════════════════════════
Budget remaining: ~6.5ε (enough for ~13 more queries at ε=0.5)
Restart backend to reset: docker compose restart backend
══════════════════════════════════════════════════════════════════════════════════
"""

# ─── Main ─────────────────────────────────────────────────────────────────────


def main() -> None:
    print("\n━━━ PrivacyLens Demo Seed ━━━\n")
    ensure_data()
    wait_for_backend()
    seed_demo_queries()
    print(DEMO_GUIDE)


if __name__ == "__main__":
    main()
