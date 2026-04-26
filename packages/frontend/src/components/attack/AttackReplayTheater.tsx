/**
 * AttackReplayTheater — §13.5 Attack Replay Theater.
 *
 * Cinematic playback of detector-flagged queries from `/v1/audit`. One
 * step per attack flag; each step shows the offending query, the
 * normalised predicate, the attack type with a short narrative, the
 * applied mitigation, and a deterministic adversary-posterior bar
 * that grows monotonically across the playback.
 *
 * Styling is dark + red — the "adversary view" framing is part of the
 * pedagogy: switching into this tab should feel like a different mode.
 *
 * Controls:
 *   - Play / pause (auto-advance on a timer)
 *   - Previous / next
 *   - Reset
 *   - Speed selector (1×, 2×)
 *
 * The component never mutates the budget, never spends ε, and never
 * surfaces real user data (it only uses fields the backend already
 * publishes: predicate text, attack type, severity, mitigation).
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { apiGet } from "../../lib/api";
import {
  buildReplaySteps,
  clampStep,
  stepCaption,
  type AttackReplayStep,
} from "../../lib/attackReplay";
import type { AuditResponse } from "shared/types";

interface AttackReplayTheaterProps {
  /** Override the default audit fetch — used by tests / storybook. */
  steps?: AttackReplayStep[];
}

const STEP_DURATION_MS = 4500;

export function AttackReplayTheater({ steps: overrideSteps }: AttackReplayTheaterProps) {
  const { data, isLoading, error } = useQuery<AuditResponse>({
    queryKey: ["audit-replay"],
    queryFn: () => apiGet<AuditResponse>("/v1/audit?limit=200"),
    staleTime: 30_000,
    enabled: !overrideSteps,
  });

  const steps = useMemo<AttackReplayStep[]>(() => {
    if (overrideSteps) return overrideSteps;
    if (!data) return [];
    return buildReplaySteps(data.entries);
  }, [overrideSteps, data]);

  const [pos, setPos] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const timerRef = useRef<number | null>(null);

  // Auto-advance while playing. Wrap to start when reaching the end so
  // the demo can loop unattended.
  useEffect(() => {
    if (!playing || steps.length === 0) return;
    const interval = STEP_DURATION_MS / speed;
    const id = window.setInterval(() => {
      setPos((p) => (p + 1) % steps.length);
    }, interval);
    timerRef.current = id;
    return () => {
      if (timerRef.current !== null) window.clearInterval(timerRef.current);
      timerRef.current = null;
    };
  }, [playing, steps.length, speed]);

  // Clamp on data churn so a refetch that shrinks the timeline doesn't
  // strand the cursor past the end.
  useEffect(() => {
    setPos((p) => clampStep(steps, p));
  }, [steps]);

  if (isLoading && !overrideSteps) {
    return (
      <div className="rounded-lg border border-rose-900 bg-zinc-950 p-8 text-center text-zinc-300 text-sm">
        Loading audit log…
      </div>
    );
  }

  if (error && !overrideSteps) {
    return (
      <div className="rounded-lg border border-rose-900 bg-zinc-950 p-8 text-center text-rose-400 text-sm">
        Failed to load audit. Is the backend reachable?
      </div>
    );
  }

  if (steps.length === 0) {
    return (
      <div className="rounded-lg border border-rose-900 bg-zinc-950 p-8 text-center text-zinc-400 text-sm">
        No attack flags in audit history yet.
      </div>
    );
  }

  const current = steps[pos];
  const caption = stepCaption(current);

  return (
    <div
      className="rounded-lg border border-rose-900 bg-zinc-950 text-zinc-100 shadow-2xl"
      data-testid="attack-replay-theater"
      style={{ fontFeatureSettings: "'tnum'" }}
    >
      {/* Header band */}
      <div className="px-5 py-3 border-b border-rose-900/50 flex items-center justify-between bg-gradient-to-r from-rose-950 to-zinc-950">
        <div className="flex items-center gap-2">
          <span className="inline-block w-2.5 h-2.5 rounded-full bg-rose-500 animate-pulse" />
          <span className="text-sm font-semibold tracking-wide uppercase">
            Adversary view
          </span>
        </div>
        <div className="text-xs text-zinc-400 font-mono">
          step {pos + 1} / {steps.length}
        </div>
      </div>

      {/* Body */}
      <div className="p-5 grid grid-cols-1 lg:grid-cols-[1fr_280px] gap-5">
        <Stage step={current} caption={caption} />
        <Posterior step={current} steps={steps} pos={pos} />
      </div>

      {/* Controls */}
      <Controls
        playing={playing}
        speed={speed}
        pos={pos}
        max={steps.length - 1}
        onPlayToggle={() => setPlaying((p) => !p)}
        onPrev={() => setPos((p) => clampStep(steps, p - 1))}
        onNext={() => setPos((p) => clampStep(steps, p + 1))}
        onReset={() => {
          setPos(0);
          setPlaying(false);
        }}
        onScrub={(v) => setPos(clampStep(steps, v))}
        onSpeed={setSpeed}
      />
    </div>
  );
}

// ─── Stage (left column: query + narrative + mitigation) ─────────────────────

function Stage({ step, caption }: { step: AttackReplayStep; caption: string }) {
  const sevColor =
    step.flag.severity === "critical"
      ? "text-rose-300 border-rose-500"
      : step.flag.severity === "warning"
      ? "text-amber-300 border-amber-500"
      : "text-blue-300 border-blue-500";
  return (
    <div data-testid="attack-replay-stage" aria-label={caption}>
      {/* Query identity row */}
      <div className="flex items-center gap-2 flex-wrap text-[11px] text-zinc-400 mb-3">
        <span className="font-mono">{step.query_id}</span>
        <span>·</span>
        <span>{new Date(step.timestamp).toLocaleString()}</span>
        {step.is_example && (
          <span className="ml-2 px-1.5 py-0.5 rounded bg-amber-900 text-amber-200 text-[10px] uppercase tracking-wide font-semibold">
            EXAMPLE
          </span>
        )}
      </div>

      {/* Attack title */}
      <div className="flex items-center gap-3 mb-2">
        <span
          className={`uppercase tracking-wider text-xs font-semibold border rounded px-2 py-0.5 ${sevColor}`}
        >
          {step.flag.type.replace(/_/g, " ")}
        </span>
        <span className={`text-[10px] uppercase ${sevColor.split(" ")[0]}`}>
          {step.flag.severity}
        </span>
      </div>

      {/* Narrative */}
      <p className="text-sm leading-relaxed text-zinc-200 mb-4">
        {step.narrative}
      </p>

      {/* Predicate */}
      {step.flag.normalized_predicate && (
        <div className="rounded border border-rose-900/50 bg-zinc-900 p-3 mb-3">
          <div className="text-[10px] uppercase tracking-wide text-rose-400 mb-1 font-semibold">
            Offending predicate
          </div>
          <div className="font-mono text-xs text-zinc-100 break-all">
            {step.flag.normalized_predicate}
          </div>
        </div>
      )}

      {/* Mitigation */}
      <div className="rounded border border-emerald-900/50 bg-emerald-950/30 p-3">
        <div className="text-[10px] uppercase tracking-wide text-emerald-300 mb-1 font-semibold">
          What PrivacyLens did
        </div>
        <div className="text-xs text-emerald-100 leading-relaxed">
          {step.mitigation}
        </div>
      </div>
    </div>
  );
}

// ─── Posterior column (right) ────────────────────────────────────────────────

function Posterior({
  step,
  steps,
  pos,
}: {
  step: AttackReplayStep;
  steps: AttackReplayStep[];
  pos: number;
}) {
  const cumPct = step.cumulative_information * 100;
  const stepPct = step.step_information * 100;
  return (
    <aside
      className="rounded border border-zinc-800 bg-zinc-900/60 p-4"
      data-testid="attack-replay-posterior"
      aria-label="Adversary information bar"
    >
      <div className="text-[10px] uppercase tracking-wide text-zinc-400 font-semibold mb-2">
        Adversary information
      </div>

      {/* Cumulative bar */}
      <div className="h-3 rounded bg-zinc-800 overflow-hidden">
        <div
          className="h-full bg-gradient-to-r from-rose-700 to-rose-400"
          style={{ width: `${cumPct.toFixed(1)}%` }}
        />
      </div>
      <div className="text-[11px] text-zinc-300 font-mono mt-1">
        cumulative {cumPct.toFixed(0)}%
      </div>
      <div className="text-[10px] text-zinc-500 font-mono">
        this step +{stepPct.toFixed(0)}%
      </div>

      {/* Step ladder — small marker for every flag in playback. */}
      <div className="mt-4">
        <div className="text-[10px] uppercase tracking-wide text-zinc-400 font-semibold mb-1.5">
          Timeline
        </div>
        <div className="grid grid-cols-12 gap-px">
          {steps.map((s, i) => {
            const at = i === pos;
            const past = i < pos;
            const sev = s.flag.severity;
            const color =
              sev === "critical"
                ? "bg-rose-500"
                : sev === "warning"
                ? "bg-amber-500"
                : "bg-blue-400";
            return (
              <span
                key={`${s.query_id}-${i}`}
                className={`inline-block h-3 ${
                  at ? "ring-2 ring-rose-300" : ""
                } ${past ? color : "bg-zinc-700"}`}
                title={`step ${i + 1}: ${s.flag.type}`}
              />
            );
          })}
        </div>
      </div>

      <p className="text-[10px] text-zinc-500 leading-relaxed mt-3">
        Posterior derived deterministically from severity, cluster
        size, and predicate similarity. No real user data is used.
      </p>
    </aside>
  );
}

// ─── Controls (bottom band) ──────────────────────────────────────────────────

function Controls({
  playing,
  speed,
  pos,
  max,
  onPlayToggle,
  onPrev,
  onNext,
  onReset,
  onScrub,
  onSpeed,
}: {
  playing: boolean;
  speed: number;
  pos: number;
  max: number;
  onPlayToggle: () => void;
  onPrev: () => void;
  onNext: () => void;
  onReset: () => void;
  onScrub: (i: number) => void;
  onSpeed: (s: number) => void;
}) {
  return (
    <div className="px-5 py-3 border-t border-rose-900/50 bg-zinc-950/80 flex items-center gap-3 flex-wrap">
      <button
        type="button"
        onClick={onPrev}
        className="text-zinc-300 hover:text-white border border-zinc-700 hover:border-zinc-500 rounded px-2 py-1 text-xs"
        data-testid="replay-prev"
        aria-label="Previous step"
      >
        ◀ Prev
      </button>
      <button
        type="button"
        onClick={onPlayToggle}
        className="text-zinc-100 bg-rose-700 hover:bg-rose-600 rounded px-3 py-1 text-xs font-semibold"
        data-testid="replay-play"
        aria-pressed={playing}
      >
        {playing ? "❚❚ Pause" : "▶ Play"}
      </button>
      <button
        type="button"
        onClick={onNext}
        className="text-zinc-300 hover:text-white border border-zinc-700 hover:border-zinc-500 rounded px-2 py-1 text-xs"
        data-testid="replay-next"
        aria-label="Next step"
      >
        Next ▶
      </button>
      <button
        type="button"
        onClick={onReset}
        className="text-zinc-400 hover:text-zinc-100 text-xs underline ml-1"
        data-testid="replay-reset"
        aria-label="Reset to first step"
      >
        Reset
      </button>

      <div className="flex-1" />

      <input
        type="range"
        min={0}
        max={max}
        value={pos}
        onChange={(e) => onScrub(Number(e.target.value))}
        aria-label="Replay position"
        data-testid="replay-scrub"
        className="w-40 accent-rose-500"
      />

      <select
        value={speed}
        onChange={(e) => onSpeed(Number(e.target.value))}
        className="bg-zinc-900 border border-zinc-700 rounded px-2 py-1 text-xs"
        data-testid="replay-speed"
        aria-label="Playback speed"
      >
        <option value={1}>1×</option>
        <option value={2}>2×</option>
        <option value={4}>4×</option>
      </select>
    </div>
  );
}

/**
 * Wrapper used by HistoryPage's tab — kept here so HistoryPage doesn't
 * need to know about the audit fetch / step build.
 */
export function AttackReplayTab() {
  return (
    <div className="space-y-3">
      <p className="text-xs text-gray-500 leading-relaxed">
        A cinematic walk-through of every detector-flagged query in the
        audit log. Each step explains <em>which</em> attack the
        detector caught, <em>why it matters</em>, and{" "}
        <em>what mitigation was applied</em>. The adversary-posterior
        bar grows monotonically: more flags = more inferable
        information.
      </p>
      <AttackReplayTheater />
    </div>
  );
}
