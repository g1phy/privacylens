#!/usr/bin/env python3
"""
Generate the synthetic employees_demo.parquet dataset with a fixed seed.

Run from the repo root:
    python data/generate_demo.py

Or from data/:
    python generate_demo.py

Dataset spec (from implementation_plan.md §7):
- 15,000 employees, 6 departments, 3 years
- salary: LogNormal(11.0, 0.35) clipped to [35k, 220k]
- Fixed seed 42 for reproducibility
"""
import pathlib
import sys

import numpy as np
import pandas as pd

OUTPUT = pathlib.Path(__file__).parent / "employees_demo.parquet"

DEPARTMENTS = ["Engineering", "Marketing", "HR", "Finance", "Design", "Legal"]
DEPT_SIZES  = [6200,          3100,         2400,  1800,     1300,     200]
LOCATIONS   = ["New York", "San Francisco", "Chicago", "Austin"]
GENDERS     = ["M", "F", "Other"]
YEARS       = [2022, 2023, 2024]


def generate(seed: int = 42) -> pd.DataFrame:
    rng = np.random.default_rng(seed)

    rows: list[dict] = []
    emp_id = 1

    for dept, size in zip(DEPARTMENTS, DEPT_SIZES):
        for _ in range(size):
            salary = int(np.clip(rng.lognormal(11.0, 0.35), 35_000, 220_000))
            age = int(rng.integers(22, 66))
            year = int(rng.choice(YEARS))
            tenure = float(np.clip(round(rng.normal(8.0, 5.0), 1), 0.0, 25.0))
            gender = rng.choice(GENDERS, p=[0.50, 0.45, 0.05])
            location = rng.choice(LOCATIONS)
            rows.append(
                {
                    "employee_id": emp_id,
                    "department":  dept,
                    "salary":      salary,
                    "age":         age,
                    "year":        year,
                    "tenure_years": tenure,
                    "gender":      str(gender),
                    "location":    str(location),
                }
            )
            emp_id += 1

    df = pd.DataFrame(rows)
    df["employee_id"] = df["employee_id"].astype("int32")
    df["salary"]      = df["salary"].astype("int32")
    df["age"]         = df["age"].astype("int32")
    df["year"]        = df["year"].astype("int32")
    return df


def main() -> None:
    print("Generating employees_demo.parquet …")
    df = generate()

    df.to_parquet(OUTPUT, index=False, engine="pyarrow")

    print(f"✓  {len(df):,} rows → {OUTPUT}")
    print()
    print("Rows by department:")
    print(df.groupby("department").size().to_string())
    print()
    print(f"Salary  min=${df['salary'].min():>8,}  max=${df['salary'].max():>8,}  "
          f"median=${df['salary'].median():>9,.0f}")
    print(f"Age     min={df['age'].min()}  max={df['age'].max()}")
    print(f"Tenure  min={df['tenure_years'].min():.1f}  max={df['tenure_years'].max():.1f}")


if __name__ == "__main__":
    try:
        import pyarrow  # noqa: F401 — ensure pyarrow is available
    except ImportError:
        sys.exit("pyarrow is required: pip install pyarrow")
    main()
