import { describe, expect, it } from "vitest";

import { FIELD_TOOLTIPS } from "./tooltips";

describe("outcome tooltip", () => {
  it("documents the MM-only Minimal Response criteria", () => {
    const tooltip = FIELD_TOOLTIPS.outcome;
    expect(tooltip).toContain("Minimal Response (MR)");
    expect(tooltip).toContain("Multiple myeloma only:");
    expect(tooltip).toContain("≥25% but <50% reduction in serum M-protein");
    expect(tooltip).toContain("50–89% reduction in 24-hour urine M-protein when measurable");
    expect(tooltip).toContain("≥50% reduction in soft tissue plasmacytomas if present");
    expect(tooltip).toContain("no new bone lesions or plasmacytomas");
    expect(tooltip).toContain("Use the response recorded by your oncology team");
  });

  it("keeps Stable Disease distinct from Minimal Response", () => {
    const tooltip = FIELD_TOOLTIPS.outcome;
    expect(tooltip).toContain("Does not meet MR or PR criteria but no disease progression either.");
  });

  it("does not describe MRD as a treatment outcome", () => {
    expect(FIELD_TOOLTIPS.outcome).not.toContain("Minimal Residual Disease");
  });

  it("states the total marrow plasma-cell criterion for Complete Response", () => {
    const tooltip = FIELD_TOOLTIPS.outcome;
    expect(tooltip).toContain("No detectable M-protein in blood and urine, <5% plasma cells in bone marrow");
    expect(tooltip).not.toContain("<5% clonal plasma cells");
  });

  it("states the absolute increase required for Progressive Disease", () => {
    const tooltip = FIELD_TOOLTIPS.outcome;
    const pdLine = tooltip.split("\n").find((line) => line.startsWith("≥25% increase")) ?? "";
    expect(pdLine).toContain("≥25% increase in serum M-protein with an absolute increase ≥0.5 g/dL");
    expect(pdLine).toContain("≥25% increase in urine M-protein with an absolute increase ≥200 mg/24h");
    expect(pdLine).toContain("Use the response recorded by your oncology team.");
    expect(tooltip).not.toContain("serum/urine M-protein");
  });
});

describe("negated status tooltips", () => {
  it("states that YES means the patient does NOT have the condition", () => {
    expect(FIELD_TOOLTIPS.noMentalHealthDisorderStatus).toBe(
      'Do you have any mental health disorders?\nSelect "YES" if you do NOT.',
    );
    expect(FIELD_TOOLTIPS.noConcomitantMedicationStatus).toBe(
      'Are you taking any concomitant medications?\nSelect "YES" if you are NOT.',
    );
    expect(FIELD_TOOLTIPS.noTobaccoUseStatus).toBe(
      'Do you currently use tobacco products?\nSelect "YES" if you do NOT.',
    );
  });
});
