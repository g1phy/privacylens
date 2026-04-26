# PrivacyLens Frontend — Design Notes

This file is the running design companion to the frontend package. The
README lists **what** ships; this document explains **why** each piece
looks and behaves the way it does. Sections §1–§12 cover the baseline
query-builder / chart / budget / history / planner stack that already
ships. §13 — this section — covers the "WOW" features that make DP
noise, trust, attacks, and reproducibility visible to the analyst.

---

## §13  WOW Frontend Capabilities

§13 adds six features on top of the baseline stack. Each one re-reads
signals the backend already publishes (`ColumnNoiseMetadata`,
`PrivacyAccounting`, `attack_flags`, `BudgetSnapshot`, the audit log,
the simulation cache) and renders them through a UX primitive that is
novel in DP tooling. They are opt-in where that makes sense, and none
of them weaken any guarantee the backend already provides: no feature
re-samples new noise from the server, widens the attack surface, or
changes ledger semantics.

The six features, in implementation priority:

| # | Feature | Category | Status |
|---|---------|----------|--------|
| 6 | Reproducible Visualization Export + Reopen | Trust / reproducibility | shipped |
| 1 | Noise Sandbox                              | Visual / interactive    | shipped |
| 3 | Trust Radar                                | Explainability / glyph  | shipped |
| 2 | What-If Console                            | Analytical / decision   | shipped |
| 4 | Attack Replay Theater                      | Experimental / narrative| shipped |
| 5 | Privacy Time Machine                       | Conceptual / session    | shipped |

### §13.1  Reproducible Visualization Export + Reopen

**Purpose.** Turn every chart / envelope into a reproducible artefact.
A DP result is only useful if a reader can verify *which* query,
*which* ε, *which* mechanism produced it. "Export" captures that
metadata onto the image itself; "Reopen" lets the analyst load the
original draft back into the Query Builder for a re-run / modification.

**UX flow.**
- On every result panel and history row, an **"⋯"** (or explicit
  *Export / Reopen*) menu offers: `Export PNG`, `Export JSON`,
  `Reopen in Query Builder`.
- **Export PNG** renders the chart SVG to a canvas, overlays a footer
  caption with `query_id`, `ε_spent` / `effective_ε`, `mechanism`,
  `δ` (Gaussian only), CI level, `timestamp`, `dataset_id`, and
  `"PrivacyLens DP result"`, and triggers download.
- **Export JSON** downloads a self-describing payload: query info
  (SQL + ε + mechanism + δ + filters), full envelope (result,
  noise metadata, privacy accounting, attack flags, cache),
  `audit_id` and a schema-version tag. The backend fingerprint is
  preserved.
- **Reopen in Query Builder** restores the original `QueryDraft`
  into `useQueryStore.activeQuery` and navigates to the Dashboard.
  Epsilon, mechanism, δ, and SQL survive the round-trip.

**Existing data used.** `QueryResultEnvelope` (full shape),
`QueryDraft` tracked in `useQueryStore.draftsById`, audit entries
(`/v1/audit`).

**Backend support needed.** None for session-local history. A
*future* cross-session Reopen would require the backend to store the
original SQL alongside the envelope (today `audit_store` has a
`sql_text` column that is currently `None` — a one-line change to
populate it would unlock cross-session Reopen). MVP disables Reopen
for audit-sourced rows with a tooltip explaining why.

**Components to create.**
- `lib/exportResult.ts` — pure helpers: `buildExportJson`,
  `drawChartImage`, `triggerDownload`, `reconstructDraft`.
- `components/common/ExportMenu.tsx` — the ⋯ menu, wraps a ref to
  the underlying SVG for PNG capture.
- Hook-up in `DashboardPage` `ResultPanel` and `QueryDetailPanel`.

**State management.** Extends `useQueryStore` with
`draftsById: Map<string, QueryDraft>` populated in
`onSuccess`/`onSimulate`. A new `reopenQuery(queryId, navigate)`
helper navigates to `/dashboard` and primes `activeQuery`.

**Failure / edge cases.**
- Envelope has no result rows → JSON export still works (metadata
  is the interesting part); PNG export is skipped with a
  `No chart to export` toast.
- Audit-sourced row (no draft) → Reopen button disabled with
  tooltip *"Query SQL not in this session — reload or re-run."*
- Browser without `canvas.toBlob` → falls back to `toDataURL` and
  an `<a download>` click.
- JSON schema tag (`"privacylens.export.v1"`) guards against
  replaying exports into incompatible future versions.

**Demo value.** *"Every screenshot in my thesis is reproducible — I
can hand this PNG to a reviewer and they can reconstruct the exact
query that produced it."*

### §13.2  Noise Sandbox

**Purpose.** Make DP noise *physically visible*. Analysts
consistently misread CI bars as hard bounds (Franzen et al., CHI
2022); a living cloud of posterior samples is an
empirically-motivated mitigation.

**UX flow.**
- Above any `DPBarChart` / `DPHistogram` result, a **"Noise Sandbox"**
  toggle.
- When on: each bar grows a faint vertical cloud of ~80 sample
  ghosts drawn client-side from `Laplace(0, σ)` / `Gaussian(0, σ)`
  using the *exact* `noise_scale` published in `ColumnNoiseMetadata`.
- A **Reroll** button (keyboard `R` when sandbox is open) redraws
  the cloud with a staggered animation.
- An **ε rescale** slider (0.1 ×, 0.5 ×, 1 ×, 2 ×, 5 ×) rescales σ
  *client-side* to preview the privacy-utility trade-off without
  spending any new budget — the slider label reminds the user this
  is a visual preview, not a new query.
- The headline CI68/CI95 overlay stays in place; the cloud is
  strictly additive.

**Existing data used.** `ColumnNoiseMetadata.noise_scale`,
`.mechanism`, `ci_half_width_*` (for the visual window), existing
`ChartDataPoint[]` from `buildChartData`.

**Backend support needed.** **None.** All sampling is client-side.

**Components to create.**
- `lib/noiseSampling.ts` — `sampleLaplace`, `sampleGaussian`,
  deterministic seeded variants for tests.
- `components/charts/NoiseSandbox.tsx` — SVG overlay group that
  composes into existing charts.

**State management.** Local component state for `enabled`,
`rerollSeed`, `epsilonScale`. No global store — the sandbox is a
*visualisation mode*, not persistent data.

**Failure / edge cases.**
- `uncertainty_type === "range_bounded"` (exponential mechanism) →
  cloud is disabled with an info tooltip: additive sampling is not
  meaningful when the CI encodes deterministic bounds.
- Suppressed rows → no samples drawn (cloud respects the ⊘ glyph).
- Extremely large σ → sample positions are clamped to the chart
  viewport so outliers don't blow the layout.

**Demo value.** 30-second demo: toggle sandbox, tap R a few times,
reviewers *see* that the headline number is one of many equally
valid draws. Then slide the ε slider to 0.1 × and watch the cloud
explode — *that is* privacy-utility trade-off.

### §13.3  Trust Radar

**Purpose.** Compress DP result trust into a single perceptual
shape. Reviewers can scan a page of results and spot the shaky ones
at a glance, even without reading the numbers.

**UX flow.**
- A 48 × 48 px SVG radar glyph on every result card and every
  history row, with five axes:
  1. **Signal strength** — `1 − noise_share` (derived from SNR).
  2. **CI tightness** — `1 − CI95_half_width / |estimate|` (clamped).
  3. **Attack calm** — `1 − severity_score(attack_flags)`.
  4. **Budget efficiency** — value-per-ε, normalised against the
     session median.
  5. **Freshness** — cache / age penalty.
- Fill colour: green if all axes ≥ 0.7, amber if any ∈ [0.3, 0.7],
  red otherwise.
- Hover → tooltip names the weakest axis; click → expanded panel
  with per-axis explanation and the raw numbers behind each score.

**Existing data used.** `ColumnNoiseMetadata`, `PrivacyAccounting`,
`attack_flags`, `cached`, envelope `cache_expires_at`, session
history for the budget-efficiency baseline.

**Backend support needed.** **None.**

**Components to create.**
- `lib/trustRadar.ts` — pure scoring: `computeTrustAxes(envelope,
  session)`, `radarSeverity(axes)`.
- `components/charts/TrustRadar.tsx` — SVG glyph, memoised on the
  axes tuple.

**State management.** Pure derivation from the envelope — no store.

**Failure / edge cases.**
- Missing fields (e.g. no noise metadata, suppressed-only result) →
  axis defaults to 0 and is marked "unavailable" in the tooltip.
- First query in a session (no baseline) → budget-efficiency axis
  defaults to 0.5 with an "insufficient history" note.
- Exponential mechanism (`range_bounded`) → CI-tightness axis uses
  range width rather than noise σ.

**Demo value.** *"These five numbers summarise the trust profile of
every answer. This green polygon is a result I'd publish. This red
spike means go re-run at higher ε."*

### §13.4  What-If Console *(shipped — priority 2)*

**Purpose.** Retrospective ε/mechanism audit. Analysts pick ε by
vibe; this lets them audit their own decisions with hindsight for
free using the simulation cache.

**UX flow.**
- `What-if 🔁` button on every History row's detail panel and the
  Dashboard result panel. Disabled with tooltip when the originating
  draft was not captured in this session (audit-only rows).
- Drawer opens with a 2 × 5 grid: rows = `{Laplace, Gaussian}`,
  columns = ε bins `{0.5, 1.0, 2.0, 5.0, 10.0}`. The drawer fans
  out 10 parallel `POST /v1/queries/simulate` calls (ε = 0 spend on
  the server) via `useQueries`; per-cell results stream in as they
  resolve.
- Each cell shows the 95% CI half-width on the *worst* column
  (shakiest-axis rule), the minimum SNR, and badges:
  `🏆 best` (Pareto-optimal by signal/ε excluding noise-dominated
  cells), `ran` (the actual choice), `noise-dom` (noise dominates
  signal).
- A summary banner at the top narrates the comparison:
  *"You spent ε=2 (gaussian); ε=0.5 (laplace) would have given a 12%
  tighter CI at 0.25× the ε cost."*
- Click a cell → reopens the variant draft in the Query Builder
  (uses the same `reopenDraft` plumbing as §13.1).

**Existing data used.** `QueryDraft.sql`, `dataset_id`, the
session-local `draftsById` map, existing `/v1/queries/simulate`
endpoint (cached via TanStack Query under
`["what-if", fingerprint, mechanism, epsilon]`).

**Backend support needed.** None — the simulate endpoint already
accepts `(epsilon, mechanism, delta)` and the existing fingerprint
folds mechanism into the cache key, so repeat opens of the drawer
are cache-hits.

**Components shipped.**
- `lib/whatIf.ts` — pure: `buildVariantGrid`, `variantDraft`,
  `metricsFromEnvelope`, `rankCells` (deterministic Pareto pick
  with smaller-ε / Laplace-first tiebreaks), `summariseGrid`,
  `canWhatIf`.
- `hooks/useWhatIfGrid.ts` — `useQueries` orchestrator. Critically,
  it does NOT call `rememberDraft` for grid variants, so opening the
  drawer doesn't pollute the session-local draft map.
- `components/whatif/WhatIfConsole.tsx` — drawer + grid + summary +
  legend.

**State management.** TanStack Query cache under
`["what-if", fingerprint, mechanism, epsilon]`. Drawer-local
`isOpen` state on the page. No new store, no global state.

**Failure / edge cases.**
- Audit-sourced row with no draft → drawer shows
  "SQL unavailable for this query" and the grid is hidden.
- Simulation rejection (policy / invalid SQL) → individual cell
  renders `error` with the backend's explanation in the title attr.
- Empty noise metadata (e.g. `result === null`) → cell shows
  "no columns" rather than a misleading 0.
- The "🏆 best" badge skips noise-dominated cells, so the demo
  doesn't proudly point at a chart the reviewer can't trust.

**Demo value.** *"Look at this 0.5 ε Laplace cell — same CI width
as my 2 ε Gaussian choice, for a quarter of the cost. I could
have saved budget."*

### §13.5  Attack Replay Theater *(shipped — priority 4)*

**Purpose.** Make DP attacks narratively legible. Attack flags are
currently lines of text in the audit log; Replay Theater turns them
into a step-by-step cinematic that makes composition risk visceral.

**UX flow.**
- New **Attack Replay** tab on the History page. The whole panel
  flips to a dark + rose theme so the "adversary view" framing is
  unambiguous.
- One step per attack flag pulled from `GET /v1/audit?limit=200`.
  Cross-query flags fire on every query that triggered them, and
  the playback walks through each in audit order.
- Per step: query id + timestamp, attack type with severity badge,
  short narrative ("differencing — paired predicates that subtract
  to a single record…"), the `normalized_predicate` in a code
  block, and the `mitigation_applied` field rendered as a green
  "what PrivacyLens did" callout.
- An adversary-posterior bar fills monotonically. The score is
  derived *deterministically* from severity, cluster size, and
  similarity — never from real user data, never from a fake ML
  model. Each step contribution saturates at 0.45 and the running
  cumulative is clamped at 1.0, so a long chain visibly approaches
  full disclosure but never overshoots.
- Controls: ◀ Prev · ▶/❚❚ Play · Next ▶ · Reset · scrub bar ·
  speed (1× / 2× / 4×). Auto-advance loops back to the start.

**Existing data used.** `AttackFlag.type`, `.severity`,
`.normalized_predicate`, `.cluster_size`, `.similarity_score`,
`.mitigation_applied`, `AuditEntry.query_id`, `.timestamp`.

**Backend support needed.** None — `GET /v1/audit` already returns
all the fields the theater consumes.

**Components shipped.**
- `lib/attackReplay.ts` — pure: `buildReplaySteps`,
  `severityWeight`, `attackBonus`, `stepInformation` (saturated at
  0.45 per step), `clampStep`, `stepCaption`. Empty-audit fallback
  emits exactly one EXAMPLE step so the theater is never blank in a
  fresh demo.
- `components/attack/AttackReplayTheater.tsx` — the dark-themed
  panel + posterior bar + controls. Exports an `AttackReplayTab`
  wrapper used by `HistoryPage`.

**State management.** Local component state only: `pos`, `playing`,
`speed`. The audit fetch reuses TanStack Query under
`["audit-replay"]` so it doesn't double-spend the query that powers
the audit table.

**Failure / edge cases.**
- Empty attack history → one synthetic EXAMPLE step (clearly
  badged `EXAMPLE`) so the demo has *something* to play.
- Audit fetch error → red error panel inside the dark theme.
- Long chain of critical flags with maxed bonuses → cumulative
  bar pegs at 100% rather than visibly overflowing.
- **Never** shows real target values. The narrative text is
  templated per attack type; the predicate is whatever the
  detector already canonicalised in the audit envelope.

**Demo value.** The single most memorable 90 seconds of a defense
demo. *"Watch what happens when I chain Q5 and Q6 — the detector
fires, the noise masks the leak by 2.3σ. This is why composition
bounds matter."*

### §13.6  Privacy Time Machine *(shipped — priority 5)*

**Purpose.** Reframe a DP session from "a sequence of point
queries" to "a trajectory through privacy-utility state-space"
that can be inspected, rewound, and branched.

**UX flow.**
- New **Time Machine** tab on the History page. The session
  history (`useQueryStore.history`) drives a coloured tick ribbon
  + a native `<input type="range">` scrubber. Each tick is colour
  coded by the worst severity of attack flags reported on that
  query: green / blue / amber / rose / grey-future.
- Three snapshot cards below the scrubber recompose at every
  scrub change:
  1. **Active query** — query_id + LIVE / CACHED / SIMULATED tags
     + per-step ε spend.
  2. **Cumulative budget** — running ε / total bar with colour
     thresholds (blue / amber / rose at 60%, 90%).
  3. **Attack flags so far** — accumulated, deduped on
     `(type, query_id, predicate)` so a single differencing flag
     reported on both source and target queries appears once.
- **🌿 Branch here** reopens the originating draft into the Query
  Builder via the same `reopenDraft` plumbing as §13.1. Disabled
  for audit-only ticks (with explanatory tooltip).
- **Save replay** downloads `privacylens_replay_YYYY-MM-DD.json`
  — a self-describing artefact (schema-tagged
  `privacylens.replay.v1`) carrying ε / cumulative ε / attack
  flag summary per step. Result rows are **redacted** so the
  export is safe to share.

**Existing data used.** `useQueryStore.history` (full envelopes
including budget snapshot), `useQueryStore.draftsById` for
branchability, no new endpoints.

**Backend support needed.** None — every signal used is already in
the envelope.

**Components shipped.**
- `lib/timeMachine.ts` — pure: `timelineFromHistory`, `snapshotAt`
  (clamps at -1 for "before any query"), `buildReplayJson`
  (schema-versioned), `canBranchAt`.
- `components/timemachine/PrivacyTimeMachine.tsx` — the scrubber
  + ticks ribbon + snapshot card grid + Branch / Save controls.

**State management.** Local scrubber position state. Branch flow
hands off to the existing `reopenDraft` plumbing; Save replay
goes through the existing `triggerDownload` helper from §13.1
(sharing the `URL.createObjectURL` revocation hygiene).

**Failure / edge cases.**
- Empty session → renders a "No history yet" empty state instead
  of a degenerate scrubber.
- Cache-hit / simulated ticks are tagged in the active-query card
  so the analyst sees free previews vs real spends.
- Out-of-range scrub indices clamp to the last tick; -1 returns
  a clean "before any query" snapshot (cumulative_epsilon = 0,
  flags = []) for symmetry.

**Demo value.** *"Drag this handle. This is what I knew at 11:04,
at 11:07, at 11:10. This branch shows what I would have seen if
I'd asked Q4' instead of Q4 — no budget spent."*

---

## Authentication UX

The auth surface is intentionally minimal: a real login form, a
session token persisted in `localStorage`, decoded identity surfaced
in the chrome, and a route guard that redirects unauthenticated
visitors to `/login`. This is **Phase A**: it is the smallest amount
of code that lets the app run with `AUTH_DEV_MODE=false` against the
real backend, leaving room for refresh tokens, SSO, and a public
signup flow without rewriting the foundation.

### Route structure

| Path | Component | Guard |
|------|-----------|-------|
| `/login` | `LoginPage` | none — visible while logged out |
| `/` | `LandingPage` | wrapped in `ProtectedRoute` |
| `/dashboard`, `/plan`, `/budget`, `/history`, `/reports` | existing pages | wrapped in `ProtectedRoute` |

`ProtectedRoute` is a thin wrapper around `<Outlet />` that reads
`useAuthStore` and either renders its children or `<Navigate
to="/login" replace>`. It runs synchronously on mount — no
suspense, no loading flash — because the store rehydrates from
`localStorage` before the first paint.

### Components

- **`pages/LoginPage.tsx`** — controlled form with `username` and
  `password` inputs and a single submit button. On submit it calls
  `loginRequest()` (in `lib/auth.ts`), pushes the result into
  `useAuthStore.login()`, and navigates to the `?next=` param (or
  `/dashboard`). Errors from the normalized `ErrorResponse` envelope
  surface inline below the form (red banner, `role="alert"`).
- **`components/common/ProtectedRoute.tsx`** — reads
  `useAuthStore(s => s.isAuthenticated())`. Returns `<Outlet />` when
  authenticated, otherwise `<Navigate to="/login?next=…" replace />`
  preserving the originally requested path.
- **`components/common/UserMenu.tsx`** — rendered in the top-right
  chrome of `AppLayout`. Shows `username · ROLE` (e.g.
  `analyst@demo.local · ANALYST`) and a `Sign out` button that calls
  `useAuthStore.logout()` and navigates to `/login`.

### Store

`stores/authStore.ts` is a Zustand store mirroring the pattern of
`stores/themeStore.ts`. Shape:

```ts
interface AuthState {
  token: string | null;
  identity: { user_id: string; tenant_id: string;
              username: string; role: Role; exp: number } | null;
  login: (resp: LoginResponse) => void;
  logout: () => void;
  isAuthenticated: () => boolean; // also checks exp
  hasRole: (...roles: Role[]) => boolean;
}
```

The store rehydrates synchronously in its initializer by reading
`localStorage["privacylens_token"]` and decoding the JWT payload
**without verifying the signature** — verification stays on the
server; the frontend only reads the claims to drive UI. An expired
token is treated as no token at all (`isAuthenticated()` returns
`false`).

### API integration

- `lib/auth.ts::loginRequest({ username, password })` issues
  `POST /v1/auth/login` with a JSON body matching the backend's
  `LoginRequest` Pydantic model. Returns the parsed `LoginResponse`
  (`access_token`, `token_type`, `user_id`, `tenant_id`, `username`,
  `role`).
- `lib/api.ts` request interceptor reads
  `useAuthStore.getState().token` and attaches `Authorization:
  Bearer <token>` to every request.
- `lib/api.ts` response interceptor normalizes errors to
  `ErrorResponse`. On HTTP 401 it additionally calls
  `useAuthStore.getState().logout()` and issues a hard redirect to
  `/login?reason=session_expired`. A redirect-loop guard skips the
  redirect when `window.location.pathname` is already `/login`, so a
  failed login attempt surfaces the backend error inline rather than
  bouncing the user.

### AUTH_DEV_MODE behavior

When the backend is started with `AUTH_DEV_MODE=true` (default for
local development), `GET /v1/auth/me` accepts `X-User-Id`,
`X-Tenant-Id`, `X-Role` headers in lieu of a JWT. The frontend does
**not** ship a UI for setting those headers — local dev still uses
the login form with a seeded user (`admin@demo.local` /
`analyst@demo.local` / `auditor@demo.local`, password `demo`). The
dev-mode header path exists for backend tests and curl-based
exploration only.

### Role-aware UI gating

`useAuthStore.hasRole("ADMIN", "ANALYST")` is the gate for
write-capable controls. Phase A uses it in two places:

1. The query submit button in `DashboardPage` is hidden for
   `AUDITOR` (read-only role still sees results, history, reports).
2. The `Register dataset` admin link (if shipped) is gated to
   `ADMIN`.

All other §13 features remain visible to every role — they are
read-only derivations and don't spend budget.

### Failure / edge cases

- **No token on a protected route** → `ProtectedRoute` redirects to
  `/login?next=<original-path>`. After successful login the user
  lands on the original path, not the dashboard.
- **Expired token** → `isAuthenticated()` returns `false` even
  though `token !== null`. The user is redirected to
  `/login?reason=session_expired` on the next protected-route render.
  An inline banner on `LoginPage` explains the redirect.
- **401 from any API call** → axios interceptor clears the store
  and redirects, bypassing per-component error handling. The
  redirect-loop guard prevents the login form's own 401 (bad
  password) from triggering a navigate-to-self.
- **Malformed JWT in localStorage** (e.g. carried over from an
  older schema) → decode throws, store falls back to logged-out
  state, the bad token is cleared on next login.
- **Storage unavailable** (Safari private mode) → the store still
  works in-memory; the user is logged out on every reload, which is
  acceptable for this phase.

---

## Admin Users UI  (Phase B)

The Phase B admin surface is two pages mounted under `/admin/*`,
both gated to the `ADMIN` role. Together they replace the
"someone with shell access ran a Python script" workflow with
something the reviewer can drive themselves.

### Route structure

| Path | Component | Guard |
|------|-----------|-------|
| `/admin/users` | `AdminUsersPage` | `ProtectedRoute` + `AdminOnlyRoute` |
| `/admin/datasets/new` | `AdminDatasetWizardPage` | `ProtectedRoute` + `AdminOnlyRoute` |

`AdminOnlyRoute` is the `ADMIN`-equivalent of `ProtectedRoute`: it
reads `useAuthStore(s => s.hasRole("ADMIN"))` and either renders
`<Outlet />` or `<Navigate to="/dashboard" replace>`. The redirect
target is intentionally the dashboard (not `/login`) — a logged-in
non-admin shouldn't be bounced back to a login form they already
satisfied.

### Nav gating

The top-nav `Admin` dropdown (`components/common/AdminNav.tsx`) is
conditionally rendered: `useAuthStore(s => s.hasRole("ADMIN"))`
gates the entire menu. Non-admin users never see the link, so
discovering the route requires either a typo in the URL bar or
being told. The `AdminOnlyRoute` guard exists for the typo case.

### `AdminUsersPage`

Two-pane layout under a single `AppLayout`:

1. **User table** (`AdminUserTable`):
   - Columns: `Username`, `Role`, `Tenant`, `Created`, plus a
     trailing column with a copy-id button.
   - Powered by TanStack Query under the key `["admin-users"]`,
     sourcing from `GET /v1/admin/users`. `staleTime` is 30 s —
     creates invalidate the query.
   - Empty state: *"No users yet — create the first one with the
     form on the right."* The form is always visible; the empty
     state is informational, not a CTA.

2. **Create user form** (`CreateUserForm`):
   - Controlled inputs: `username`, `password`, `role`
     (dropdown: `ADMIN` / `ANALYST` / `AUDITOR`), `tenant_id`
     (default = current admin's tenant).
   - Client-side validation:
     | Field | Rule |
     |-------|------|
     | `username` | non-empty, ≤ 100 chars |
     | `password` | non-empty, ≥ 8 chars |
     | `role` | must be one of three |
     | `tenant_id` | non-empty |
   - Submit calls `apiPost("/v1/admin/users", body)` then invalidates
     `["admin-users"]`. Resets to the default role (`ANALYST`) and
     clears the password input on success.
   - Inline `role="alert"` red banner under the form for backend
     errors; the most common (`409 duplicate_username`) gets a
     specific message *"A user with that username already exists."*
   - Submit button is disabled while the mutation is in flight
     (`busy` state).

### Validation + success/error states

- **Form-level**: each input has its own error message slot; the
  field's border turns rose-300 when the message is present.
- **Submit-level**: a single banner aggregates server errors
  (`400`/`409`/`500`).
- **Success**: a toast (`role="status"`) confirms creation
  (*"Created `newhire@demo.local` as ANALYST"*) and the new row
  appears in the table after the query invalidation.

---

## Dataset Onboarding Wizard  (Phase B)

`AdminDatasetWizardPage` at `/admin/datasets/new` is a four-step
linear wizard that calls the three endpoints from
[backend.md → Dataset Upload / Inference API](backend.md). Each
step is its own component under
`components/admin/dataset-wizard/`; the page composes them and
holds the wizard state (`useReducer`).

### Step 1 — Upload file

- File `<input type="file" accept=".csv,.parquet">` plus a
  drop-zone that toggles a hover style.
- On selection, validates locally:
  - extension must be `.csv` or `.parquet`
  - file size must be < `200 MiB` (mirrors the backend default;
    the actual limit is enforced server-side)
- A primary button **Upload** posts to
  `/v1/admin/datasets/uploads` as multipart `FormData`. Progress
  bar reads from axios `onUploadProgress` so the operator sees
  feedback for multi-second uploads.
- On `200`, the wizard records `upload_id`, `file_type`, and
  `filename` in state and advances to Step 2.
- Errors:
  | Backend code | UI message |
  |--------------|-----------|
  | `unsupported_file_type` | *"PrivacyLens accepts CSV and Parquet only."* |
  | `file_too_large` | *"File exceeds the 200 MiB limit. Split or filter the file before upload."* |
  | `invalid_file` | *"DuckDB couldn't read this file. Check it's valid CSV/Parquet."* |
  | network / 5xx | *"Upload failed — try again or check the backend logs."* |

### Step 2 — Schema inference preview

- On entry, the wizard fires `POST /v1/admin/datasets/uploads/{id}/infer`
  via TanStack Query (`["admin-dataset-infer", upload_id]`,
  `staleTime: Infinity` — the same upload always yields the same
  inference).
- Renders three blocks:
  1. **Header strip** — file name + format badge + row count.
  2. **Sample rows table** — first 10 rows, scrollable horizontally,
     plain monospace cells.
  3. **Inferred columns table** — name, inferred type, observed
     min/max (numeric only), distinct count, null count.
- A primary button **Continue** advances to Step 3, copying the
  inferred columns into the wizard's editable schema state. The
  backend's `inferred_type` becomes the seed `type`, and the
  observed bounds become the seed `configured_min` / `configured_max`
  (the user is then expected to *widen* these to capture the safe
  domain, not narrow them).

### Step 3 — Configure bounds & aggregations

Form for the user-controlled portion of `DatasetConfig`:

- **Top-level fields**:
  - `dataset_id` (slug; lowercase, `[a-z0-9_]+`)
  - `display_name`
  - `description` (optional textarea)
  - `table_name` (defaults to `dataset_id`; the operator can
    override if it must alias an existing DuckDB view)
  - `epsilon_budget_total` (number, > 0)
  - `min_group_size` (integer, ≥ 1)
  - `allowed_aggregations` (multi-select chips:
    `count`, `sum`, `mean`, `histogram`, `percentile`)
- **Per-column block**, one card per inferred column:
  - read-only: name + inferred type
  - editable: `type` dropdown (the operator can downgrade
    `categorical` to `text`, etc.)
  - editable for `numeric` / `integer`: `configured_min`,
    `configured_max`. Pre-filled with observed bounds, with a hint
    "*observed: 18,500 – 312,000 — widen this if you expect new
    rows outside the range*".
  - `forbidden` toggle — when on, the column is registered but
    queries that reference it fail. Useful for sensitive columns
    you want to import for join-keys but never expose.

Validation runs on every change:
- numeric/integer columns must have `configured_min < configured_max`.
- at least one `allowed_aggregations` checkbox must be ticked.
- `dataset_id` must match `^[a-z][a-z0-9_]{0,49}$`.

The **Continue** button is disabled until the form is valid; the
disabled-reason tooltip enumerates the violations.

### Step 4 — Register

- Reviews the configured schema in a read-only summary card, then
  posts to `/v1/admin/datasets`.
- A `force` toggle is hidden by default and revealed when the
  backend returns `409 dataset_schema_conflict`. Toggling it on and
  re-submitting passes `force: true` (the diff is shown so the
  operator knows what they're agreeing to).
- On `200`:
  - Success card: *"`salaries_2026` is registered. 15,234 rows,
    audit event `dataset_registered`. Bounds check: passed."*
  - Two CTA buttons: **Open in Query Builder** (navigates to
    `/dashboard?dataset=salaries_2026`) and **Register another**
    (resets the wizard).
- Errors:
  | Backend code | UI message |
  |--------------|-----------|
  | `bounds_violation` | List the violating columns and per-column %. Suggest widening bounds in Step 3 — clicking the suggestion jumps back to that step. |
  | `dataset_schema_conflict` | Show the diff. Reveal the `force` toggle. |
  | `forbidden` | *"Your role no longer has admin privileges. Sign in again."* (rare; happens if the admin's role was changed mid-wizard.) |
  | network / 5xx | Generic banner + retry button. |

### How a registered dataset appears in the query builder

The dataset list on the Dashboard is powered by `GET /v1/datasets`
via TanStack Query (`["datasets"]`). After the wizard's success
step, the **Open in Query Builder** CTA invalidates that query, so
the new dataset is available in the dropdown the moment the
operator lands on `/dashboard`. No backend restart required (Step
4 calls `register_parquet_view` server-side as part of the
register call).

### State management

The wizard's local state is a `useReducer` keyed by step:

```ts
type WizardState =
  | { step: "upload"; file: File | null; error?: string }
  | { step: "infer"; upload: UploadResponse }
  | { step: "configure"; upload: UploadResponse;
      inference: InferenceResponse; schema: EditableSchema }
  | { step: "register"; upload: UploadResponse;
      schema: EditableSchema; force: boolean; error?: string }
  | { step: "done"; result: RegistrationReceipt };
```

No global store — the wizard is intentionally session-local;
abandoning halfway through is fine (the staging file ages out
after 24 h server-side).

### Failure / edge cases

- Refresh / navigation away in the middle of the wizard discards
  state. Step 1 simply re-uploads; Steps 2/3 require restarting
  from Step 1 because `upload_id` is gone from memory. We do not
  persist wizard state to localStorage — staging files outlive
  browser sessions, and resuming an old wizard against a new
  staged file would be confusing.
- A file uploaded but never registered creates a stale staging
  file. Phase B does not auto-reap; an operator who wants to
  reclaim space deletes `data/uploads/*` manually.
- Bounds-validation errors do **not** delete the staged file —
  the operator may re-submit Step 4 with corrected bounds without
  re-uploading.

---

## Cross-cutting concerns

### Reproducibility

All six features are *strictly* derivations of signals the backend
already publishes. No feature re-samples new noise, requests
additional budget, or mutates audit state. Export (§13.1) is the
canonical artefact that makes any displayed number verifiable by a
third party.

### Accessibility

- All toggles are native `<button>` with `aria-pressed`.
- Chart meaning never depends on colour alone: Noise Sandbox adds
  *width and density*, Trust Radar adds *shape*, Attack Replay
  Theater adds *narrative caption*, and CI bars retain the `⊘`
  glyph for suppressed groups.
- Keyboard shortcuts (Noise Sandbox `R`; Time Machine `←`/`→`) are
  always mirrored by visible on-screen controls.

### Light / Dark theme

Every §13 component reads its palette from the same
`useChartPalette()` / semantic token cascade introduced in §12.8.
No feature hard-codes hex colours.

### Trust preservation

Features 4 and 5 render *educational* adversary views, never real
private values. The replay narrator's "what an attacker could
infer" text is always bounded by the publicly visible predicate
and cluster structure — it is the *DP guarantee made legible*, not
a leak of private data.
