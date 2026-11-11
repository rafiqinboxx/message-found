#!/usr/bin/env node

import fs from "node:fs/promises";
import path from "node:path";
import crypto from "node:crypto";
import { Workbook } from "@oai/artifact-tool";

const PROJECT_ROOT = process.cwd();
const INPUT_DIR = path.join(PROJECT_ROOT, "outputs/synthesis_blind_support_comparison");
const REVIEWED_PATH = path.join(INPUT_DIR, "pairwise_semantic_evaluation_CLAUDE_REVIEWED.csv");
const MAPPING_PATH = path.join(INPUT_DIR, "admin/hidden_mapping.json");
const MANIFEST_PATH = path.join(INPUT_DIR, "admin/source_manifest.json");
const OUTPUT_DIR = path.join(INPUT_DIR, "deblinded_results");
const PROVIDERS = ["NOTEBOOKLM", "GEMINI_DIRECT", "SOL_DIRECT"];
const VERDICTS = ["SUPPORTED", "AMBIGUOUS", "NOT_SUPPORTED"];
const EXPECTED_TOTALS = { SUPPORTED: 130, AMBIGUOUS: 82, NOT_SUPPORTED: 28 };
const HISTORICAL = { GEMINI_DIRECT: 63.53, SOL_DIRECT: 81.73 };

function sha256(text) {
  return crypto.createHash("sha256").update(text).digest("hex");
}

function pct(value, total) {
  return total ? Math.round((10000 * value) / total) / 100 : 0;
}

function csvCell(value) {
  const stringValue = value == null ? "" : String(value);
  return `"${stringValue.replaceAll('"', '""')}"`;
}

function toCSV(rows, fields) {
  const lines = [fields.map(csvCell).join(",")];
  for (const row of rows) lines.push(fields.map((field) => csvCell(row[field])).join(","));
  return `${lines.join("\n")}\n`;
}

function rowsFromValues(values) {
  const headers = values[0].map((value) => String(value ?? ""));
  return values.slice(1).map((valuesRow) => Object.fromEntries(
    headers.map((header, index) => [header, String(valuesRow[index] ?? "")]),
  ));
}

function countVerdicts(rows) {
  const counts = { SUPPORTED: 0, AMBIGUOUS: 0, NOT_SUPPORTED: 0 };
  for (const row of rows) {
    if (!VERDICTS.includes(row.reviewer_verdict)) {
      throw new Error(`invalid or blank reviewer verdict for ${row.anonymous_pair_id}`);
    }
    counts[row.reviewer_verdict] += 1;
  }
  return counts;
}

function rleKey(row) {
  return `${row.provider}\u0000${row.original_rle_id}`;
}

function countsSummary(rows) {
  const counts = countVerdicts(rows);
  const total = rows.length;
  return {
    total_relationships: total,
    ...counts,
    support_percent: pct(counts.SUPPORTED, total),
    ambiguous_percent: pct(counts.AMBIGUOUS, total),
    not_supported_percent: pct(counts.NOT_SUPPORTED, total),
    non_rejected_relationship_rate_percent: pct(counts.SUPPORTED + counts.AMBIGUOUS, total),
  };
}

function weaknessLabel(metric) {
  if (metric.AMBIGUOUS > metric.NOT_SUPPORTED) return "mostly AMBIGUOUS";
  if (metric.NOT_SUPPORTED > metric.AMBIGUOUS) return "mostly NOT_SUPPORTED";
  return "evenly split between AMBIGUOUS and NOT_SUPPORTED";
}

function idsAndTitles(metrics) {
  return metrics.map((metric) => ({
    original_rle_id: metric.original_rle_id,
    title: metric.title,
    supported: metric.SUPPORTED,
    total_relationships: metric.total_relationships,
  }));
}

function formatRleList(items) {
  if (!items.length) return "None";
  return items.map((item) => `${item.original_rle_id} — ${item.title}`).join("; ");
}

async function main() {
  const [reviewedText, mappingText, manifestText] = await Promise.all([
    fs.readFile(REVIEWED_PATH, "utf8"),
    fs.readFile(MAPPING_PATH, "utf8"),
    fs.readFile(MANIFEST_PATH, "utf8"),
  ]);

  const reviewedWorkbook = await Workbook.fromCSV(reviewedText, { sheetName: "Claude Review" });
  const reviewedSheet = reviewedWorkbook.worksheets.getItem("Claude Review");
  const reviewedRows = rowsFromValues(reviewedSheet.getUsedRange(true).values);
  const mappingPayload = JSON.parse(mappingText);
  const sourceManifest = JSON.parse(manifestText);
  const mappingRows = mappingPayload.pairs;

  if (reviewedRows.length !== 240) throw new Error(`expected 240 Claude rows, found ${reviewedRows.length}`);
  const pairIds = reviewedRows.map((row) => row.anonymous_pair_id);
  if (new Set(pairIds).size !== 240) throw new Error("Claude review contains duplicate anonymous_pair_id values");
  const lockedTotals = countVerdicts(reviewedRows);
  if (JSON.stringify(lockedTotals) !== JSON.stringify(EXPECTED_TOTALS)) {
    throw new Error(`Claude totals mismatch: ${JSON.stringify(lockedTotals)}`);
  }

  if (!Array.isArray(mappingRows) || mappingRows.length !== 240) {
    throw new Error(`expected 240 hidden mapping rows, found ${mappingRows?.length}`);
  }
  const mappingByPair = new Map();
  for (const row of mappingRows) {
    if (mappingByPair.has(row.anonymous_pair_id)) {
      throw new Error(`duplicate hidden mapping for ${row.anonymous_pair_id}`);
    }
    mappingByPair.set(row.anonymous_pair_id, row);
  }
  const unresolved = pairIds.filter((pairId) => !mappingByPair.has(pairId));
  const extras = [...mappingByPair.keys()].filter((pairId) => !new Set(pairIds).has(pairId));
  if (unresolved.length || extras.length) {
    throw new Error(`mapping mismatch: unresolved=${unresolved.length}, extras=${extras.length}`);
  }

  const deblindedRows = reviewedRows.map((reviewed) => {
    const mapping = mappingByPair.get(reviewed.anonymous_pair_id);
    return {
      anonymous_pair_id: reviewed.anonymous_pair_id,
      anonymous_rle_id: reviewed.anonymous_rle_id,
      provider: mapping.provider,
      original_rle_id: mapping.original_rle_id,
      original_title: mapping.original_title,
      evidence_id: mapping.evidence_id,
      source_artifact_path: mapping.source_artifact_path,
      claim_text: reviewed.claim_text,
      evidence_text: reviewed.evidence_text,
      source_context: reviewed.source_context,
      reviewer_verdict: reviewed.reviewer_verdict,
      reviewer_reason: reviewed.reviewer_reason,
    };
  });

  const groupedRles = new Map();
  for (const row of deblindedRows) {
    const key = rleKey(row);
    if (!groupedRles.has(key)) groupedRles.set(key, []);
    groupedRles.get(key).push(row);
  }
  const perRle = [...groupedRles.values()].map((rows) => {
    const summary = countsSummary(rows);
    return {
      provider: rows[0].provider,
      original_rle_id: rows[0].original_rle_id,
      title: rows[0].original_title,
      ...summary,
      claim_text: rows[0].claim_text,
      weakness_shape: weaknessLabel(summary),
    };
  }).sort((a, b) => {
    const providerOrder = PROVIDERS.indexOf(a.provider) - PROVIDERS.indexOf(b.provider);
    return providerOrder || a.support_percent - b.support_percent || a.original_rle_id.localeCompare(b.original_rle_id);
  });

  const providerMetrics = {};
  const supportedOnly = {};
  for (const provider of PROVIDERS) {
    const rows = deblindedRows.filter((row) => row.provider === provider);
    const rles = perRle.filter((row) => row.provider === provider);
    const summary = countsSummary(rows);
    const weakTotal = summary.AMBIGUOUS + summary.NOT_SUPPORTED;
    const lowestThree = rles.slice(0, 3).map((metric) => {
      const weakRows = rows.filter((row) =>
        row.original_rle_id === metric.original_rle_id && row.reviewer_verdict !== "SUPPORTED"
      );
      return {
        ...metric,
        claude_weak_relationship_reasons: weakRows.map((row) => ({
          evidence_id: row.evidence_id,
          verdict: row.reviewer_verdict,
          reason: row.reviewer_reason,
        })),
      };
    });
    const ambiguousHigh = rles.filter((metric) => metric.ambiguous_percent >= 50).map((metric) => ({
      ...metric,
      claude_ambiguous_reasons: rows.filter((row) =>
        row.original_rle_id === metric.original_rle_id && row.reviewer_verdict === "AMBIGUOUS"
      ).map((row) => ({ evidence_id: row.evidence_id, reason: row.reviewer_reason })),
    }));
    providerMetrics[provider] = {
      provider,
      rle_count: rles.length,
      ...summary,
      weak_relationship_shape: {
        weak_relationships: weakTotal,
        ambiguous_count: summary.AMBIGUOUS,
        ambiguous_share_of_weak_percent: pct(summary.AMBIGUOUS, weakTotal),
        not_supported_count: summary.NOT_SUPPORTED,
        not_supported_share_of_weak_percent: pct(summary.NOT_SUPPORTED, weakTotal),
      },
      flagged_rles: {
        ambiguous_at_least_50_percent: ambiguousHigh,
        not_supported_at_least_25_percent: rles.filter((metric) => metric.not_supported_percent >= 25),
        support_100_percent: rles.filter((metric) => metric.support_percent === 100),
        support_below_50_percent: rles.filter((metric) => metric.support_percent < 50),
      },
      lowest_performing_three_rles: lowestThree,
    };
    supportedOnly[provider] = {
      original_rle_count: rles.length,
      rles_with_at_least_1_supported: rles.filter((metric) => metric.SUPPORTED >= 1).length,
      rles_with_at_least_2_supported: rles.filter((metric) => metric.SUPPORTED >= 2).length,
      rles_with_at_least_3_supported: rles.filter((metric) => metric.SUPPORTED >= 3).length,
      rles_with_zero_supported: rles.filter((metric) => metric.SUPPORTED === 0).length,
      rles_with_fewer_than_2_supported: idsAndTitles(rles.filter((metric) => metric.SUPPORTED < 2)),
      rles_with_fewer_than_3_supported: idsAndTitles(rles.filter((metric) => metric.SUPPORTED < 3)),
    };
  }

  const ranking = PROVIDERS.map((provider) => ({
    provider,
    support_percent: providerMetrics[provider].support_percent,
  })).sort((a, b) => b.support_percent - a.support_percent);
  const historicalComparison = {
    methodology: "OLD = Gemini-as-verifier; NEW = Claude blinded reviewer",
    GEMINI_DIRECT: {
      old_gemini_verifier_support_percent: HISTORICAL.GEMINI_DIRECT,
      new_claude_blind_support_percent: providerMetrics.GEMINI_DIRECT.support_percent,
      delta_percentage_points: Math.round(100 * (providerMetrics.GEMINI_DIRECT.support_percent - HISTORICAL.GEMINI_DIRECT)) / 100,
    },
    SOL_DIRECT: {
      old_gemini_verifier_support_percent: HISTORICAL.SOL_DIRECT,
      new_claude_blind_support_percent: providerMetrics.SOL_DIRECT.support_percent,
      delta_percentage_points: Math.round(100 * (providerMetrics.SOL_DIRECT.support_percent - HISTORICAL.SOL_DIRECT)) / 100,
    },
  };
  const metricsPayload = {
    metric_definition: "SUPPORTED / total relationships; AMBIGUOUS does not count as supported",
    non_rejected_definition: "(SUPPORTED + AMBIGUOUS) / total relationships; this is not semantic support",
    providers: providerMetrics,
    raw_semantic_support_ranking: ranking,
    historical_score_comparison: historicalComparison,
  };

  const lines = [
    "# Three-Way Blinded Support Results — Deblinded",
    "",
    "This report mechanically applies the hidden provider mapping to Claude's locked blinded judgments. No verdict or reason was modified, and no new semantic judgment was performed.",
    "",
    "## Integrity checks",
    "",
    `- Claude rows: ${reviewedRows.length}`,
    `- Mapped rows: ${deblindedRows.length}`,
    `- Unresolved mappings: ${unresolved.length}`,
    `- Claude totals: SUPPORTED ${lockedTotals.SUPPORTED}; AMBIGUOUS ${lockedTotals.AMBIGUOUS}; NOT_SUPPORTED ${lockedTotals.NOT_SUPPORTED}`,
    "- Verdicts modified: no",
    "- External API calls: zero",
    "",
    "## Main comparison",
    "",
    "| Metric | NotebookLM | Gemini Direct | Sol Direct |",
    "|---|---:|---:|---:|",
    `| RLEs | ${providerMetrics.NOTEBOOKLM.rle_count} | ${providerMetrics.GEMINI_DIRECT.rle_count} | ${providerMetrics.SOL_DIRECT.rle_count} |`,
    `| Relationships | ${providerMetrics.NOTEBOOKLM.total_relationships} | ${providerMetrics.GEMINI_DIRECT.total_relationships} | ${providerMetrics.SOL_DIRECT.total_relationships} |`,
    `| SUPPORTED | ${providerMetrics.NOTEBOOKLM.SUPPORTED} | ${providerMetrics.GEMINI_DIRECT.SUPPORTED} | ${providerMetrics.SOL_DIRECT.SUPPORTED} |`,
    `| AMBIGUOUS | ${providerMetrics.NOTEBOOKLM.AMBIGUOUS} | ${providerMetrics.GEMINI_DIRECT.AMBIGUOUS} | ${providerMetrics.SOL_DIRECT.AMBIGUOUS} |`,
    `| NOT_SUPPORTED | ${providerMetrics.NOTEBOOKLM.NOT_SUPPORTED} | ${providerMetrics.GEMINI_DIRECT.NOT_SUPPORTED} | ${providerMetrics.SOL_DIRECT.NOT_SUPPORTED} |`,
    `| Support % | ${providerMetrics.NOTEBOOKLM.support_percent.toFixed(2)}% | ${providerMetrics.GEMINI_DIRECT.support_percent.toFixed(2)}% | ${providerMetrics.SOL_DIRECT.support_percent.toFixed(2)}% |`,
    `| Non-rejected % | ${providerMetrics.NOTEBOOKLM.non_rejected_relationship_rate_percent.toFixed(2)}% | ${providerMetrics.GEMINI_DIRECT.non_rejected_relationship_rate_percent.toFixed(2)}% | ${providerMetrics.SOL_DIRECT.non_rejected_relationship_rate_percent.toFixed(2)}% |`,
    `| RLEs >=2 supported | ${supportedOnly.NOTEBOOKLM.rles_with_at_least_2_supported} | ${supportedOnly.GEMINI_DIRECT.rles_with_at_least_2_supported} | ${supportedOnly.SOL_DIRECT.rles_with_at_least_2_supported} |`,
    `| RLEs >=3 supported | ${supportedOnly.NOTEBOOKLM.rles_with_at_least_3_supported} | ${supportedOnly.GEMINI_DIRECT.rles_with_at_least_3_supported} | ${supportedOnly.SOL_DIRECT.rles_with_at_least_3_supported} |`,
    "",
    "## Ranking by raw semantic support",
    "",
    ...ranking.map((item, index) => `${index + 1}. ${item.provider}: ${item.support_percent.toFixed(2)}%`),
    "",
    "This ranking measures evidence-attachment precision only. It is not a final synthesis-quality or product-architecture ranking.",
    "",
    "## Per-RLE failure shape",
  ];

  for (const provider of PROVIDERS) {
    const metrics = providerMetrics[provider];
    lines.push(
      "",
      `### ${provider}`,
      "",
      `Weak relationships: ${metrics.weak_relationship_shape.weak_relationships}; ${metrics.weak_relationship_shape.ambiguous_share_of_weak_percent.toFixed(2)}% AMBIGUOUS and ${metrics.weak_relationship_shape.not_supported_share_of_weak_percent.toFixed(2)}% NOT_SUPPORTED.`,
      "",
      "Lowest-performing three RLEs:",
    );
    for (const rle of metrics.lowest_performing_three_rles) {
      lines.push(
        "",
        `- **${rle.original_rle_id} — ${rle.title}**: ${rle.SUPPORTED}/${rle.total_relationships} SUPPORTED, ${rle.AMBIGUOUS} AMBIGUOUS, ${rle.NOT_SUPPORTED} NOT_SUPPORTED (${rle.support_percent.toFixed(2)}% support; ${rle.weakness_shape}).`,
      );
      for (const reason of rle.claude_weak_relationship_reasons) {
        lines.push(`  - ${reason.verdict}, ${reason.evidence_id}: ${reason.reason}`);
      }
    }
    lines.push(
      "",
      `RLEs with >=50% AMBIGUOUS: ${formatRleList(metrics.flagged_rles.ambiguous_at_least_50_percent)}`,
      `RLEs with >=25% NOT_SUPPORTED: ${formatRleList(metrics.flagged_rles.not_supported_at_least_25_percent)}`,
      `RLEs with 100% support: ${formatRleList(metrics.flagged_rles.support_100_percent)}`,
      `RLEs below 50% support: ${formatRleList(metrics.flagged_rles.support_below_50_percent)}`,
    );
    for (const rle of metrics.flagged_rles.ambiguous_at_least_50_percent) {
      lines.push(
        "",
        `#### High-ambiguity claim: ${rle.original_rle_id} — ${rle.title}`,
        "",
        rle.claim_text,
        "",
        `Counts: ${rle.SUPPORTED} SUPPORTED, ${rle.AMBIGUOUS} AMBIGUOUS, ${rle.NOT_SUPPORTED} NOT_SUPPORTED out of ${rle.total_relationships}.`,
        "",
        "Claude's AMBIGUOUS reasons:",
      );
      for (const reason of rle.claude_ambiguous_reasons) {
        lines.push(`- ${reason.evidence_id}: ${reason.reason}`);
      }
    }
  }

  lines.push(
    "",
    "## Strict supported-only survival",
    "",
  );
  for (const provider of PROVIDERS) {
    const survival = supportedOnly[provider];
    lines.push(
      `- **${provider}:** ${survival.rles_with_at_least_1_supported}/${survival.original_rle_count} RLEs retain >=1 support; ${survival.rles_with_at_least_2_supported} retain >=2; ${survival.rles_with_at_least_3_supported} retain >=3; ${survival.rles_with_zero_supported} retain zero.`,
      `  - Fewer than 2: ${formatRleList(survival.rles_with_fewer_than_2_supported)}`,
      `  - Fewer than 3: ${formatRleList(survival.rles_with_fewer_than_3_supported)}`,
    );
  }

  lines.push(
    "",
    "## Historical score comparison",
    "",
    "OLD = Gemini-as-verifier. NEW = Claude blinded reviewer. The old scores are context, not ground truth.",
    "",
    `- Gemini Direct: OLD ${HISTORICAL.GEMINI_DIRECT.toFixed(2)}%; NEW ${providerMetrics.GEMINI_DIRECT.support_percent.toFixed(2)}%; delta ${historicalComparison.GEMINI_DIRECT.delta_percentage_points >= 0 ? "+" : ""}${historicalComparison.GEMINI_DIRECT.delta_percentage_points.toFixed(2)} percentage points.`,
    `- Sol Direct: OLD ${HISTORICAL.SOL_DIRECT.toFixed(2)}%; NEW ${providerMetrics.SOL_DIRECT.support_percent.toFixed(2)}%; delta ${historicalComparison.SOL_DIRECT.delta_percentage_points >= 0 ? "+" : ""}${historicalComparison.SOL_DIRECT.delta_percentage_points.toFixed(2)} percentage points.`,
    "",
    "## Methodological disclosure",
    "",
    "Claude disclosed that in an earlier project turn it had seen one of the NotebookLM reports closely and recognized that some claim wording might be familiar. Provider labels were not supplied, the hidden mapping was not accessed, all 240 judgments were completed before deblinding, and Claude stated it judged evidence-to-claim support only. This does not automatically invalidate the review, but it is a limitation to consider before architecture freeze.",
    "",
    "The reviewer instructions referenced an `admin/` directory. Claude stated it did not access it.",
    "",
    "## Interpretation boundaries",
    "",
    "- This measures evidence-attachment precision.",
    "- It does not by itself measure theme recall.",
    "- It does not by itself measure marketer usefulness.",
    "- It does not by itself measure narrative quality.",
    "- A narrower synthesis can score higher without discovering better themes.",
    "- Broad or bundled claims may score lower even when the underlying evidence territory is useful; no artificial specificity adjustment has been applied.",
    "- Final architecture selection requires interpreting these results alongside theme quality and workflow considerations.",
    "",
    "THREE-WAY BLINDED SUPPORT RESULTS DEBLINDED — PM REVIEW REQUIRED",
    "",
  );

  const audit = {
    status: "COMPLETED",
    completed_at: new Date().toISOString(),
    task: "DEBLINDING_AND_METRICS",
    inputs: {
      claude_reviewed_csv: { path: path.relative(PROJECT_ROOT, REVIEWED_PATH), sha256: sha256(reviewedText) },
      hidden_mapping: { path: path.relative(PROJECT_ROOT, MAPPING_PATH), sha256: sha256(mappingText) },
      preparation_manifest: { path: path.relative(PROJECT_ROOT, MANIFEST_PATH), sha256: sha256(manifestText) },
    },
    integrity: {
      claude_rows: reviewedRows.length,
      unique_claude_pair_ids: new Set(pairIds).size,
      hidden_mapping_rows: mappingRows.length,
      unique_hidden_mapping_pair_ids: mappingByPair.size,
      mapped_rows: deblindedRows.length,
      unresolved_mapping_ids: unresolved,
      extra_hidden_mapping_ids: extras,
      claude_locked_totals: lockedTotals,
      source_manifest_total_blinded_rows: sourceManifest.total_blinded_pair_rows,
    },
    verdicts_modified: false,
    reviewer_reasons_modified: false,
    new_semantic_judgments: 0,
    external_api_calls: 0,
    final_architecture_decision_made: false,
    methodological_disclosures: [
      "Claude disclosed prior familiarity with one NotebookLM report's wording.",
      "Provider labels were not supplied and Claude stated it did not access the referenced admin directory.",
      "All 240 judgments were completed before deblinding.",
    ],
  };

  await fs.mkdir(OUTPUT_DIR, { recursive: false });
  const deblindedFields = [
    "anonymous_pair_id", "anonymous_rle_id", "provider", "original_rle_id",
    "original_title", "evidence_id", "source_artifact_path", "claim_text",
    "evidence_text", "source_context", "reviewer_verdict", "reviewer_reason",
  ];
  const perRleFields = [
    "provider", "original_rle_id", "title", "total_relationships", "SUPPORTED",
    "AMBIGUOUS", "NOT_SUPPORTED", "support_percent", "ambiguous_percent",
    "not_supported_percent",
  ];
  await Promise.all([
    fs.writeFile(path.join(OUTPUT_DIR, "deblinded_relationships.csv"), toCSV(deblindedRows, deblindedFields), "utf8"),
    fs.writeFile(path.join(OUTPUT_DIR, "provider_metrics.json"), `${JSON.stringify(metricsPayload, null, 2)}\n`, "utf8"),
    fs.writeFile(path.join(OUTPUT_DIR, "per_rle_metrics.csv"), toCSV(perRle, perRleFields), "utf8"),
    fs.writeFile(path.join(OUTPUT_DIR, "supported_only_survival.json"), `${JSON.stringify(supportedOnly, null, 2)}\n`, "utf8"),
    fs.writeFile(path.join(OUTPUT_DIR, "THREE_WAY_DEBLINDED_RESULTS.md"), lines.join("\n"), "utf8"),
    fs.writeFile(path.join(OUTPUT_DIR, "deblinding_audit.json"), `${JSON.stringify(audit, null, 2)}\n`, "utf8"),
  ]);

  // Re-import the two authored CSVs through artifact-tool and verify their tabular shapes.
  const finalDeblinded = await Workbook.fromCSV(
    await fs.readFile(path.join(OUTPUT_DIR, "deblinded_relationships.csv"), "utf8"),
    { sheetName: "Deblinded" },
  );
  const finalRles = await Workbook.fromCSV(
    await fs.readFile(path.join(OUTPUT_DIR, "per_rle_metrics.csv"), "utf8"),
    { sheetName: "Per RLE" },
  );
  const deblindedRange = finalDeblinded.worksheets.getItem("Deblinded").getUsedRange(true);
  const rleRange = finalRles.worksheets.getItem("Per RLE").getUsedRange(true);
  if (deblindedRange.values.length !== 241 || rleRange.values.length !== 31) {
    throw new Error(`final CSV shape mismatch: deblinded=${deblindedRange.values.length}, rles=${rleRange.values.length}`);
  }
  const inspection = await finalRles.inspect({
    kind: "table",
    range: "Per RLE!A1:J31",
    include: "values",
    tableMaxRows: 5,
    tableMaxCols: 10,
    maxChars: 3000,
  });
  console.log(JSON.stringify({
    status: "COMPLETED",
    output_dir: path.relative(PROJECT_ROOT, OUTPUT_DIR),
    claude_totals: lockedTotals,
    provider_support_percent: Object.fromEntries(PROVIDERS.map((provider) => [provider, providerMetrics[provider].support_percent])),
    artifact_tool_validation: { deblinded_rows: 240, per_rle_rows: 30 },
    compact_inspection_available: Boolean(inspection),
    external_api_calls: 0,
  }, null, 2));
}

await main();
