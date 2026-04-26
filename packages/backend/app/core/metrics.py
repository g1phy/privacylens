"""
Prometheus metrics for PrivacyLens.

Exposed via ``GET /metrics`` in the default text format. Counters/gauges
are process-local; with multiple backend replicas each exposes its own
series, and Prometheus aggregates via the scrape target's ``instance``
label.

Labels are kept low-cardinality on purpose: ``status`` and ``type`` are
small enums, and no user/tenant ids appear as labels — those would
explode cardinality and leak identifiers into metric storage.
"""
from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge

# Dedicated registry so the /metrics payload contains only our series
# (no default process/gc collectors leak in).
REGISTRY = CollectorRegistry()


# ─── Counters ────────────────────────────────────────────────────────────────

QUERIES_TOTAL = Counter(
    "privacylens_queries_total",
    "Total number of DP queries processed, by terminal status.",
    labelnames=("status",),
    registry=REGISTRY,
)
# status ∈ {"completed", "failed", "rejected", "simulated"}

EPSILON_SPENT_TOTAL = Counter(
    "privacylens_epsilon_spent_total",
    "Cumulative epsilon debited from budgets by committed queries.",
    registry=REGISTRY,
)

SUPPRESSED_ROWS_TOTAL = Counter(
    "privacylens_suppressed_rows_total",
    "Total result rows suppressed by the noisy-threshold check.",
    registry=REGISTRY,
)

ATTACK_FLAGS_TOTAL = Counter(
    "privacylens_attack_flags_total",
    "Attack flags raised by the detector, by flag type.",
    labelnames=("type",),
    registry=REGISTRY,
)
# type ∈ {"differencing", "averaging", "probing", "cross_user_correlation"}

BUDGET_402_TOTAL = Counter(
    "privacylens_budget_402_total",
    "HTTP 402 responses returned because a budget was exhausted.",
    registry=REGISTRY,
)

# ─── Gauges ──────────────────────────────────────────────────────────────────

WS_CONNECTIONS = Gauge(
    "privacylens_ws_connections",
    "Number of currently-open WebSocket connections on this replica.",
    registry=REGISTRY,
)


# ─── Test helpers ────────────────────────────────────────────────────────────


def _counter_value(counter: Counter, **labels: str) -> float:
    """Read the current value of a (possibly labelled) counter."""
    if labels:
        return counter.labels(**labels)._value.get()  # type: ignore[attr-defined]
    return counter._value.get()  # type: ignore[attr-defined]
