/**
 * Post-processing script for openapi-typescript output.
 *
 * openapi-typescript v7 generates a `components` object with nested schemas.
 * This script appends named TypeScript type aliases so the frontend can import
 * types directly:
 *
 *   import type { QueryResultEnvelope } from 'shared/types';
 *
 * instead of the verbose:
 *
 *   import type { components } from 'shared/types';
 *   type QueryResultEnvelope = components['schemas']['QueryResultEnvelope'];
 *
 * Run via: node scripts/add-named-exports.js
 * (called automatically by `make generate-types` after openapi-typescript)
 */

const fs = require("fs");
const path = require("path");

const TYPES_FILE = path.resolve(__dirname, "../packages/shared/types.ts");

const NAMED_EXPORTS = [
  "QueryStatus",
  "SuppressionReason",
  "NoiseLevel",
  "MechanismType",
  "CompositionMethod",
  "AttackType",
  "AttackSeverity",
  "AllowedAggregation",
  "BudgetScopeDetail",
  "DatasetBudget",
  "BudgetSnapshot",
  "PrivacyAccounting",
  "ColumnNoiseMetadata",
  "NoiseMetadata",
  "ResultRow",
  "QueryResult",
  "AttackFlag",
  "QueryMetadata",
  "SimulationRecommendation",
  "SimulationExtension",
  "QueryResultEnvelope",
  "ErrorResponse",
  "DatasetSummary",
  "DatasetsResponse",
  "ColumnDefinition",
  "DatasetSchemaResponse",
  "FilterClause",
  "CohortGroupResult",
  "CohortPreviewResponse",
  "AuditEntry",
  "AuditResponse",
  "BudgetResponse",
  "BudgetUpdateEvent",
  "BudgetWarningEvent",
  "BudgetExhaustedEvent",
  "QueryProgressEvent",
  "QueryCompletedEvent",
  "QueryFailedEvent",
  "QueryRejectedEvent",
  "AttackFlagRaisedEvent",
  "WsServerEvent",
];

let content = fs.readFileSync(TYPES_FILE, "utf-8");

// Only append if the file looks like raw openapi-typescript output
// (contains `components` but not already named exports)
if (content.includes("export interface components") && !content.includes("export type QueryResultEnvelope")) {
  const namedAliases = NAMED_EXPORTS.map(
    (name) => `export type ${name} = components["schemas"]["${name}"];`
  ).join("\n");

  const wsUnion = `
export type WsServerEvent =
  | BudgetUpdateEvent
  | BudgetWarningEvent
  | BudgetExhaustedEvent
  | QueryProgressEvent
  | QueryCompletedEvent
  | QueryFailedEvent
  | QueryRejectedEvent
  | AttackFlagRaisedEvent;`;

  content +=
    "\n\n// ─── Named exports (added by scripts/add-named-exports.js) ───────────────────\n\n" +
    namedAliases +
    wsUnion +
    "\n";

  fs.writeFileSync(TYPES_FILE, content);
  console.log("✓ Named exports appended to types.ts");
} else {
  console.log("✓ types.ts already has named exports — no changes needed");
}
