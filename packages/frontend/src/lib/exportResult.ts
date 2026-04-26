/**
 * exportResult.ts — §13.1 Reproducible Visualization Export + Reopen.
 *
 * Pure helpers for turning a live `QueryResultEnvelope` + its originating
 * `QueryDraft` into a reproducible artefact: a self-describing JSON
 * payload, and a PNG rendered from the chart's SVG with a captioned
 * footer burnt onto the image itself.
 *
 * Design rules:
 *   1. `buildExportJson` / `reconstructDraft` are pure and
 *      deterministic. They never read the DOM, never fetch, never
 *      touch localStorage. The tests drive them directly.
 *   2. `drawChartImage` and `triggerDownload` do DOM/Canvas work and
 *      are therefore kept as thin imperative functions that return
 *      promises. They degrade gracefully when `canvas.toBlob` is
 *      unavailable (old Safari) by falling back to `toDataURL`.
 *   3. No new noise, no new API calls, no ε spend. Export is
 *      *strictly* a derivation of signals the backend already
 *      published — see frontend.md §13.1.
 */

import type { QueryResultEnvelope } from "shared/types";
import type { QueryDraft } from "../types/query-draft";
import { createDraft } from "./queryDraft";

// ─── Schema versioning ────────────────────────────────────────────────────────

/**
 * Schema tag for exported JSON. Bump when the shape changes in a way
 * that would break a reader. Readers should refuse to reopen a file
 * whose `schema` is not in their known set.
 */
export const EXPORT_SCHEMA = "privacylens.export.v1";

// ─── JSON payload shape ───────────────────────────────────────────────────────

/**
 * The self-describing JSON artefact. It carries both the envelope
 * (what the user saw) and the draft (what the user typed) so a
 * reviewer can reconstruct the exact query that produced the chart.
 *
 * `draft` is `null` for audit-sourced exports (the server does not
 * currently persist SQL alongside the envelope — see
 * `audit_store.sql_text`, which is `None` in the MVP).
 */
export interface ExportedResult {
  schema: typeof EXPORT_SCHEMA;
  exported_at: string;
  envelope: QueryResultEnvelope;
  draft: {
    dataset_id: string;
    sql: string;
    epsilon: number;
    mechanism: QueryDraft["mechanism"];
    delta: number | null;
    min_group_size: number;
    sensitivity_hints: QueryDraft["sensitivity_hints"];
  } | null;
}

/**
 * Build a reproducible JSON artefact from an envelope + optional draft.
 * Pure — takes no DOM, no fetch, no clock read beyond `new Date()`.
 */
export function buildExportJson(
  envelope: QueryResultEnvelope,
  draft: QueryDraft | null,
  now: Date = new Date()
): ExportedResult {
  return {
    schema: EXPORT_SCHEMA,
    exported_at: now.toISOString(),
    envelope,
    draft: draft
      ? {
          dataset_id: draft.dataset_id,
          sql: draft.sql,
          epsilon: draft.epsilon,
          mechanism: draft.mechanism,
          delta: draft.delta ?? null,
          min_group_size: draft.min_group_size,
          sensitivity_hints: draft.sensitivity_hints,
        }
      : null,
  };
}

/**
 * Reverse direction: pull a `QueryDraft` back out of an
 * `ExportedResult`. Returns null if the payload is audit-sourced or
 * the schema tag is unknown. Never throws — readers should gracefully
 * skip incompatible files.
 */
export function reconstructDraft(
  payload: ExportedResult | null | undefined
): QueryDraft | null {
  if (!payload || payload.schema !== EXPORT_SCHEMA) return null;
  if (!payload.draft) return null;
  const d = payload.draft;
  return createDraft({
    datasetId: d.dataset_id,
    sql: d.sql,
    epsilon: d.epsilon,
    mechanism: d.mechanism,
    delta: d.delta ?? undefined,
    minGroupSize: d.min_group_size,
    sensitivityHints: d.sensitivity_hints,
  });
}

// ─── Filename helpers ─────────────────────────────────────────────────────────

/**
 * Build a safe, human-readable filename for an export. Includes the
 * truncated `query_id` so multiple exports from the same session don't
 * collide, and a `.json` / `.png` suffix.
 *
 * Example: `privacylens_b3f2c1a8_2026-04-25.json`
 */
export function exportFilename(
  envelope: QueryResultEnvelope,
  kind: "json" | "png",
  now: Date = new Date()
): string {
  const short = (envelope.query_id ?? "result").slice(0, 8).replace(/[^a-zA-Z0-9]/g, "");
  const ymd = now.toISOString().slice(0, 10);
  return `privacylens_${short}_${ymd}.${kind}`;
}

// ─── Caption construction (pure, testable) ────────────────────────────────────

/**
 * Lines burnt onto the PNG footer. Kept pure so the unit tests can
 * assert the exact caption content without spinning up a canvas.
 */
export function buildCaptionLines(
  envelope: QueryResultEnvelope,
  now: Date = new Date()
): string[] {
  const pa = envelope.privacy_accounting;
  const mechLine =
    pa.mechanism_used === "gaussian"
      ? `Mechanism: Gaussian · δ=${pa.delta_spent}`
      : `Mechanism: ${pa.mechanism_used}`;
  const simTag = envelope.simulated ? " · SIMULATED" : "";
  const cacheTag = envelope.cached ? " · from cache" : "";
  const stamp = envelope.cache_expires_at ?? now.toISOString();

  return [
    `PrivacyLens DP result${simTag}${cacheTag}`,
    `query_id: ${envelope.query_id}`,
    `${mechLine} · ε spent: ${pa.epsilon_spent.toFixed(4)} · ε eff: ${pa.effective_epsilon}`,
    `generated: ${stamp}`,
  ];
}

// ─── Reopen eligibility ───────────────────────────────────────────────────────

/**
 * A history row is "reopenable" only when the originating draft was
 * captured client-side in this session. Audit-sourced rows (loaded
 * cold from `/v1/audit` in a fresh session) will not be in the map —
 * the UI disables the Reopen action and shows a tooltip for those.
 *
 * Extracted from the component for testability.
 */
export function canReopen(
  queryId: string,
  drafts: ReadonlyMap<string, QueryDraft>
): boolean {
  return drafts.has(queryId);
}

// ─── Imperative: download a blob ──────────────────────────────────────────────

/**
 * Trigger a browser download for a blob-ish payload. Handles the
 * `URL.createObjectURL` dance, clicks a hidden anchor, revokes the
 * URL. Safe to call with either a `Blob` or a base64 data URL.
 */
export function triggerDownload(
  blobOrUrl: Blob | string,
  filename: string
): void {
  const url =
    typeof blobOrUrl === "string" ? blobOrUrl : URL.createObjectURL(blobOrUrl);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.style.display = "none";
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  if (typeof blobOrUrl !== "string") {
    // Defer revoke to the next tick so browsers actually save the file.
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
}

// ─── JSON export ──────────────────────────────────────────────────────────────

/**
 * One-shot: build the JSON payload and trigger a download.
 */
export function exportEnvelopeJson(
  envelope: QueryResultEnvelope,
  draft: QueryDraft | null,
  now: Date = new Date()
): void {
  const payload = buildExportJson(envelope, draft, now);
  const blob = new Blob([JSON.stringify(payload, null, 2)], {
    type: "application/json",
  });
  triggerDownload(blob, exportFilename(envelope, "json", now));
}

// ─── PNG export ───────────────────────────────────────────────────────────────

/**
 * Rasterise an SVG element into a PNG Blob (or data URL fallback),
 * with a captioned footer. Returns a promise that rejects if the SVG
 * can't be serialised or the image can't be loaded — the UI handles
 * that by showing a small toast, *not* by throwing up.
 */
export async function drawChartImage(
  svg: SVGSVGElement,
  caption: string[],
  opts: { footerLineHeight?: number; padding?: number; background?: string } = {}
): Promise<Blob> {
  const footerLineHeight = opts.footerLineHeight ?? 14;
  const padding = opts.padding ?? 12;
  const background = opts.background ?? "#ffffff";

  const svgW =
    svg.width?.baseVal?.value ||
    Number(svg.getAttribute("width")) ||
    svg.clientWidth ||
    600;
  const svgH =
    svg.height?.baseVal?.value ||
    Number(svg.getAttribute("height")) ||
    svg.clientHeight ||
    320;

  const footerH =
    caption.length > 0 ? caption.length * footerLineHeight + padding * 2 : 0;

  const canvas = document.createElement("canvas");
  canvas.width = svgW;
  canvas.height = svgH + footerH;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Canvas 2D context unavailable");

  // Serialise SVG → data URL
  const xml = new XMLSerializer().serializeToString(svg);
  const svgBlob = new Blob([xml], { type: "image/svg+xml;charset=utf-8" });
  const svgUrl = URL.createObjectURL(svgBlob);

  try {
    const img = await loadImage(svgUrl);
    ctx.fillStyle = background;
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, svgW, svgH);

    if (caption.length > 0) {
      ctx.fillStyle = "#f9fafb";
      ctx.fillRect(0, svgH, canvas.width, footerH);
      ctx.fillStyle = "#374151";
      ctx.font = "11px ui-monospace, SFMono-Regular, Menlo, monospace";
      ctx.textBaseline = "top";
      caption.forEach((line, i) => {
        ctx.fillText(line, padding, svgH + padding + i * footerLineHeight);
      });
    }

    return await canvasToBlob(canvas);
  } finally {
    URL.revokeObjectURL(svgUrl);
  }
}

function loadImage(src: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("Failed to rasterise SVG"));
    img.src = src;
  });
}

function canvasToBlob(canvas: HTMLCanvasElement): Promise<Blob> {
  return new Promise((resolve, reject) => {
    if (typeof canvas.toBlob === "function") {
      canvas.toBlob(
        (blob) => {
          if (blob) resolve(blob);
          else reject(new Error("canvas.toBlob returned null"));
        },
        "image/png"
      );
    } else {
      // Old Safari fallback.
      try {
        const dataUrl = canvas.toDataURL("image/png");
        const byteString = atob(dataUrl.split(",")[1]);
        const bytes = new Uint8Array(byteString.length);
        for (let i = 0; i < byteString.length; i++) {
          bytes[i] = byteString.charCodeAt(i);
        }
        resolve(new Blob([bytes], { type: "image/png" }));
      } catch (e) {
        reject(e);
      }
    }
  });
}

/**
 * One-shot: rasterise the given SVG and trigger a PNG download with
 * the envelope's caption burnt on. Returns a promise so the caller
 * can show a spinner, if it wants one.
 */
export async function exportEnvelopePng(
  envelope: QueryResultEnvelope,
  svg: SVGSVGElement,
  now: Date = new Date()
): Promise<void> {
  const caption = buildCaptionLines(envelope, now);
  const blob = await drawChartImage(svg, caption);
  triggerDownload(blob, exportFilename(envelope, "png", now));
}
