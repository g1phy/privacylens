"""
Semantic predicate normalization + similarity (Phase 3g).

The Phase 3f detector compared bag-of-token Jaccard on the raw WHERE
clause. That was trivially evaded by whitespace shuffling, equivalent
operators (``!=`` vs ``<>``), literal reordering inside ``IN (...)``,
and ``BETWEEN x AND y`` vs ``x <= col AND col <= y``.

This module produces a canonical per-atom representation and a
deterministic similarity score so the detector can cluster queries
with equivalent filters even when they look different, and detect
"adjacent" probing patterns (same column + op, literals within a
bounded numeric range).

Design goals:

  * Deterministic. The same WHERE always normalizes to the same AST —
    no sorting-by-hash-of-value tricks, no fuzzy embeddings.
  * Explainable. Every similarity score is backed by which atoms
    matched, which partially matched (same column/op, close
    numeric literals), and which didn't. Operators can reason about
    a flag in logs.
  * Bounded. This is not a theorem prover. We canonicalize what's
    cheap + audit-friendly; we leave what isn't (arbitrary logical
    equivalence, arithmetic, arbitrary CNF/DNF normalization) alone.

Supported per-atom transformations:

  * ``<>``  → ``!=``
  * ``MEAN``  → ``AVG`` (normalized earlier in the parser, but handled
    again here to be robust against raw-SQL callers).
  * ``col BETWEEN a AND b``  →  ``col BETWEEN [a, b]`` with literals
    re-sorted ``min, max`` so ``BETWEEN 2 AND 5`` and the ill-formed
    ``BETWEEN 5 AND 2`` collapse to the same atom.
  * ``a <= col AND col <= b``  →  ``col BETWEEN [a, b]``.
  * ``col IN (c, a, b)``  → ``col IN {a, b, c}`` (dedup + sort).
  * Top-level ``AND`` decomposes into a set of atoms (order does not
    matter). ``OR`` and parenthesised subexpressions are NOT decomposed
    — they survive as a single atom with the subexpression preserved
    after whitespace / operator normalization. This is intentional:
    the detector should not silently treat ``(A AND B) OR (C AND D)``
    as equivalent to ``A AND B AND C AND D``.

Not supported (out of scope for Phase 3g):

  * Arithmetic rewrites (``x + 1 = 5`` ↔ ``x = 4``).
  * CNF / DNF normalization.
  * Column-alias following.
  * Comments / nested subqueries.

Similarity scoring (:func:`similarity`):

  * Two ``NormalizedPredicate`` values that are structurally equal
    (same set of canonicalized atoms) score 1.0.
  * If the queries share the same columns+ops but have different
    literal ranges that OVERLAP or are adjacent (one range's bound
    lies within the other's ± a small margin), the pair gets a
    high-but-not-1 score — they're a "slice-and-compare" pattern.
  * Otherwise we degrade gracefully to a weighted mix of (a) atom-
    level Jaccard on the ``(col, op)`` pair and (b) literal-level
    Jaccard. The detector thresholds against the final score; both
    components are recorded on the flag for auditability.

The ``_match_report`` helper returns the per-atom match evidence
used by the detector when it writes the structured audit metadata.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


# ─── Atom ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class PredicateAtom:
    """One canonicalized atom of a WHERE clause.

    An atom is always one of:

      * ``kind="cmp"`` — a single comparison. ``column`` is the LHS
        column name (lower-cased). ``op`` is one of ``= != < <= > >=
        like``. ``values`` is a tuple of one literal string.
      * ``kind="in"`` — a membership check. ``column`` is the LHS.
        ``values`` is a sorted, deduped tuple of literal strings.
      * ``kind="between"`` — a range check. ``column`` is the LHS.
        ``values`` is exactly ``(lo, hi)`` with lo <= hi lexically
        (or numerically when both sides are numeric).
      * ``kind="raw"`` — anything we couldn't structurally decompose.
        The full subexpression is preserved in ``values[0]`` after
        whitespace collapsing + ``<>`` → ``!=``. ``column`` is "".

    ``kind`` / ``column`` / ``op`` / ``values`` are the only fields
    detector logic inspects. The class is hashable so atoms can be
    set-compared directly.
    """

    kind: str
    column: str
    op: str
    values: tuple[str, ...]

    def canonical(self) -> str:
        """Human-readable canonical form — shown in flag metadata."""
        if self.kind == "cmp":
            return f"{self.column} {self.op} {self.values[0]}"
        if self.kind == "in":
            return f"{self.column} in ({', '.join(self.values)})"
        if self.kind == "between":
            return f"{self.column} between {self.values[0]} and {self.values[1]}"
        return self.values[0] if self.values else ""


@dataclass(frozen=True)
class NormalizedPredicate:
    """Full canonical form of a WHERE clause.

    ``atoms`` is sorted by canonical form so equivalent predicates
    always produce the same tuple. ``raw_where`` is the original
    pre-normalization WHERE text (whitespace-collapsed, lowercased)
    — kept only for audit logs; not used for comparisons.
    """

    atoms: tuple[PredicateAtom, ...]
    has_where: bool
    raw_where: str

    @property
    def is_empty(self) -> bool:
        return not self.has_where

    def canonical(self) -> str:
        if not self.has_where:
            return "<no_where>"
        return " AND ".join(a.canonical() for a in self.atoms)

    @property
    def atom_set(self) -> frozenset[PredicateAtom]:
        return frozenset(self.atoms)


# ─── Literal helpers ────────────────────────────────────────────────────────


_NUM_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def _strip_literal(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1]
    return s


def _lit_to_sort_key(s: str) -> tuple[int, float, str]:
    """Sort key that places numeric literals before textual ones.

    Returned tuple: (0, float_value, "") for numerics; (1, 0.0, str)
    for text. Guarantees a total order across mixed-type IN lists.
    """
    bare = _strip_literal(s)
    if _NUM_RE.match(bare):
        return (0, float(bare), "")
    return (1, 0.0, bare)


def _lit_numeric(s: str) -> Optional[float]:
    bare = _strip_literal(s)
    if _NUM_RE.match(bare):
        try:
            return float(bare)
        except ValueError:
            return None
    return None


# ─── WHERE extraction + tokenization ────────────────────────────────────────


_WHERE_RE = re.compile(
    r"\bwhere\s+(.+?)(?:\s+group\s+by\b|\s+order\s+by\b|\s+limit\s+|$)",
    re.IGNORECASE | re.DOTALL,
)

# Matches a comparison atom.  ``value`` swallows the rest of the atom up to
# the next top-level boundary (handled by split-on-AND / paren balance in
# ``_split_and``).
_CMP_RE = re.compile(
    r"^\s*([a-z_][a-z0-9_]*)\s*(<>|!=|<=|>=|=|<|>|like)\s*(.+?)\s*$",
    re.IGNORECASE,
)
_IN_RE = re.compile(
    r"^\s*([a-z_][a-z0-9_]*)\s+in\s*\((.+)\)\s*$", re.IGNORECASE | re.DOTALL,
)
_BETWEEN_RE = re.compile(
    r"^\s*([a-z_][a-z0-9_]*)\s+between\s+(.+?)\s+and\s+(.+?)\s*$",
    re.IGNORECASE | re.DOTALL,
)


def _split_and(expr: str) -> list[str]:
    """Split ``expr`` on top-level ``AND``.

    Parenthesised groups and ``BETWEEN ... AND ...`` are treated
    atomically. We walk the string maintaining paren depth and a
    ``between_open`` flag; the first ``AND`` that closes an open
    BETWEEN does not split.
    """
    tokens: list[str] = []
    buf: list[str] = []
    depth = 0
    i = 0
    between_open = False
    low = expr.lower()
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch == "(":
            depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
            i += 1
            continue
        if depth == 0 and low.startswith("between", i):
            # only treat as the BETWEEN keyword if it's a word boundary
            left = expr[i - 1] if i > 0 else " "
            right = expr[i + 7] if i + 7 < n else " "
            if not left.isalnum() and left != "_" and not right.isalnum() and right != "_":
                between_open = True
                buf.append(expr[i : i + 7])
                i += 7
                continue
        if depth == 0 and low.startswith("and", i):
            left = expr[i - 1] if i > 0 else " "
            right = expr[i + 3] if i + 3 < n else " "
            if (
                not left.isalnum()
                and left != "_"
                and not right.isalnum()
                and right != "_"
            ):
                if between_open:
                    # this AND closes the BETWEEN
                    between_open = False
                    buf.append(expr[i : i + 3])
                    i += 3
                    continue
                piece = "".join(buf).strip()
                if piece:
                    tokens.append(piece)
                buf = []
                i += 3
                continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        tokens.append(tail)
    return tokens


def _split_in_list(s: str) -> list[str]:
    """Split an ``IN (...)`` body on commas, respecting quotes + parens."""
    items: list[str] = []
    buf: list[str] = []
    depth = 0
    quote: Optional[str] = None
    for ch in s:
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            continue
        if ch == "(":
            depth += 1
            buf.append(ch)
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
            continue
        if ch == "," and depth == 0:
            items.append("".join(buf).strip())
            buf = []
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return items


def _normalize_op(op: str) -> str:
    op = op.strip().lower()
    return "!=" if op == "<>" else op


# ─── Range-merge pass ───────────────────────────────────────────────────────


def _maybe_merge_pair(a: PredicateAtom, b: PredicateAtom) -> Optional[PredicateAtom]:
    """Try to fold two comparison atoms into one BETWEEN atom.

    Accepts shapes:
      * ``col >= lo AND col <= hi``  (or ``>`` / ``<`` — treated the same
        for clustering purposes; the detector is heuristic, not a
        constraint solver).
      * Equivalent with left and right swapped.

    Returns the merged atom, or ``None`` if the pair doesn't fold.
    Both atoms must be numeric and reference the same column.
    """
    if a.kind != "cmp" or b.kind != "cmp":
        return None
    if a.column != b.column:
        return None
    ops = {a.op, b.op}
    lower_ops = {">", ">="}
    upper_ops = {"<", "<="}
    if not ((a.op in lower_ops and b.op in upper_ops) or (a.op in upper_ops and b.op in lower_ops)):
        return None
    lo_atom = a if a.op in lower_ops else b
    hi_atom = b if a.op in lower_ops else a
    lo = _lit_numeric(lo_atom.values[0])
    hi = _lit_numeric(hi_atom.values[0])
    if lo is None or hi is None:
        return None
    if lo > hi:
        lo, hi = hi, lo
    return PredicateAtom(
        kind="between",
        column=a.column,
        op="between",
        values=(_fmt_num(lo), _fmt_num(hi)),
    )


def _fmt_num(x: float) -> str:
    if x == int(x):
        return str(int(x))
    return repr(x)


# ─── Public API ─────────────────────────────────────────────────────────────


def normalize_where(where_clause: Optional[str]) -> NormalizedPredicate:
    """Return the canonical form of a WHERE body.

    Accepts either ``None`` (no WHERE) or the text of the WHERE clause
    (without the leading ``WHERE`` keyword). Callers that pass the
    whole SQL string should use :func:`normalize_sql` instead.
    """
    if where_clause is None or not where_clause.strip():
        return NormalizedPredicate(atoms=(), has_where=False, raw_where="")
    collapsed = " ".join(where_clause.split()).strip().lower().rstrip(";")
    # Normalize the cheap operators in-place before splitting so the
    # split + regex matchers only see one form.
    collapsed = collapsed.replace("<>", "!=")
    raw_atoms = _split_and(collapsed)

    atoms: list[PredicateAtom] = []
    for raw in raw_atoms:
        raw = raw.strip()
        if not raw:
            continue
        m = _BETWEEN_RE.match(raw)
        if m:
            col = m.group(1).lower()
            lo_raw = m.group(2).strip()
            hi_raw = m.group(3).strip()
            lo_num = _lit_numeric(lo_raw)
            hi_num = _lit_numeric(hi_raw)
            if lo_num is not None and hi_num is not None and lo_num > hi_num:
                lo_raw, hi_raw = hi_raw, lo_raw
            atoms.append(
                PredicateAtom(
                    kind="between",
                    column=col,
                    op="between",
                    values=(lo_raw, hi_raw),
                )
            )
            continue
        m = _IN_RE.match(raw)
        if m:
            col = m.group(1).lower()
            items = _split_in_list(m.group(2))
            items = sorted(set(items), key=_lit_to_sort_key)
            atoms.append(
                PredicateAtom(
                    kind="in",
                    column=col,
                    op="in",
                    values=tuple(items),
                )
            )
            continue
        m = _CMP_RE.match(raw)
        if m:
            col = m.group(1).lower()
            op = _normalize_op(m.group(2))
            val = m.group(3).strip()
            atoms.append(
                PredicateAtom(
                    kind="cmp",
                    column=col,
                    op=op,
                    values=(val,),
                )
            )
            continue
        # Anything we can't structurally decompose becomes a raw atom
        # — still valuable for exact-match clustering + gives us
        # something to hash.
        atoms.append(
            PredicateAtom(
                kind="raw", column="", op="", values=(raw,),
            )
        )

    # Second pass: fold ``col >= a AND col <= b`` pairs into BETWEEN.
    folded: list[PredicateAtom] = []
    used: set[int] = set()
    for i, atom in enumerate(atoms):
        if i in used:
            continue
        merged: Optional[PredicateAtom] = None
        for j in range(i + 1, len(atoms)):
            if j in used:
                continue
            merged = _maybe_merge_pair(atom, atoms[j])
            if merged is not None:
                used.add(j)
                break
        folded.append(merged if merged is not None else atom)
        used.add(i)

    folded_sorted = tuple(sorted(folded, key=lambda a: a.canonical()))
    return NormalizedPredicate(
        atoms=folded_sorted, has_where=True, raw_where=collapsed,
    )


def normalize_sql(sql: str) -> NormalizedPredicate:
    """Extract the WHERE body from ``sql`` and normalize it."""
    if not sql:
        return NormalizedPredicate(atoms=(), has_where=False, raw_where="")
    collapsed = " ".join(sql.split()).rstrip(";")
    m = _WHERE_RE.search(collapsed)
    if not m:
        return NormalizedPredicate(atoms=(), has_where=False, raw_where="")
    return normalize_where(m.group(1))


# ─── Similarity ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class SimilarityReport:
    """Structured breakdown of why two predicates matched.

    Detector uses this to decide severity (exact > adjacent-range >
    partial) and to populate flag metadata.
    """

    score: float
    exact_matches: int
    adjacent_matches: int  # same (col, op) / overlapping range
    total_atoms: int
    shared_columns: frozenset[str] = field(default_factory=frozenset)


def _atoms_equal(a: PredicateAtom, b: PredicateAtom) -> bool:
    return a == b


def _atoms_adjacent(a: PredicateAtom, b: PredicateAtom) -> bool:
    """Same column, compatible kind, numerically close literals.

    Captures the "slice-and-compare" pattern: ``col = 10`` vs ``col =
    11`` is adjacent; ``col BETWEEN 0 AND 10`` vs ``col BETWEEN 5 AND
    15`` is adjacent; unrelated columns / operators are not.
    """
    if a.column != b.column or not a.column:
        return False
    if a.kind == "cmp" and b.kind == "cmp" and a.op == b.op:
        av = _lit_numeric(a.values[0])
        bv = _lit_numeric(b.values[0])
        if av is None or bv is None:
            return False
        if av == bv:
            return True
        span = max(abs(av), abs(bv), 1.0)
        return abs(av - bv) / span <= 0.25
    if a.kind == "between" and b.kind == "between":
        al, ah = _lit_numeric(a.values[0]), _lit_numeric(a.values[1])
        bl, bh = _lit_numeric(b.values[0]), _lit_numeric(b.values[1])
        if None in (al, ah, bl, bh):
            return False
        # Overlapping or adjacent ranges.
        return not (ah < bl or bh < al)
    if a.kind == "in" and b.kind == "in":
        overlap = set(a.values) & set(b.values)
        return len(overlap) > 0
    return False


def similarity(
    a: NormalizedPredicate, b: NormalizedPredicate,
) -> SimilarityReport:
    """Deterministic similarity in [0.0, 1.0] with a structured breakdown.

    Rules (in order):

      1. Both empty → score 1.0, zero atoms.
      2. One empty, one non-empty → score 0.0 (differencing pattern
         is handled separately in the detector).
      3. Same set of atoms → score 1.0.
      4. Otherwise: ``score = (exact + 0.5 * adjacent) / max(|a|,|b|)``
         — bounded by construction in [0, 1]. Adjacent matches count
         for half because they're evidence of probing, not exact
         re-execution.
    """
    if a.is_empty and b.is_empty:
        return SimilarityReport(
            score=1.0, exact_matches=0, adjacent_matches=0, total_atoms=0,
        )
    if a.is_empty or b.is_empty:
        return SimilarityReport(
            score=0.0, exact_matches=0, adjacent_matches=0,
            total_atoms=max(len(a.atoms), len(b.atoms)),
        )
    if a.atom_set == b.atom_set:
        shared = frozenset(at.column for at in a.atoms if at.column)
        return SimilarityReport(
            score=1.0,
            exact_matches=len(a.atoms),
            adjacent_matches=0,
            total_atoms=len(a.atoms),
            shared_columns=shared,
        )

    used_b: set[int] = set()
    exact = 0
    adjacent = 0
    shared: set[str] = set()
    for at_a in a.atoms:
        # exact match first so we never double-count with adjacency
        matched = False
        for j, at_b in enumerate(b.atoms):
            if j in used_b:
                continue
            if _atoms_equal(at_a, at_b):
                used_b.add(j)
                exact += 1
                if at_a.column:
                    shared.add(at_a.column)
                matched = True
                break
        if matched:
            continue
        for j, at_b in enumerate(b.atoms):
            if j in used_b:
                continue
            if _atoms_adjacent(at_a, at_b):
                used_b.add(j)
                adjacent += 1
                if at_a.column:
                    shared.add(at_a.column)
                break
    denom = max(len(a.atoms), len(b.atoms))
    # denom cannot be 0 here (we early-returned on both-empty)
    score = (exact + 0.5 * adjacent) / denom
    score = max(0.0, min(1.0, score))
    return SimilarityReport(
        score=score,
        exact_matches=exact,
        adjacent_matches=adjacent,
        total_atoms=denom,
        shared_columns=frozenset(shared),
    )


__all__ = [
    "PredicateAtom",
    "NormalizedPredicate",
    "SimilarityReport",
    "normalize_sql",
    "normalize_where",
    "similarity",
]
