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
});
