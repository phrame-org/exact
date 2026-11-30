// The qualitative adequacy answers render as Yes / No / Unknown (#788).
//
// cb#5986 made them tri-state patient facts. The trial-details row used to be a
// plain boolean, so Unknown painted the same dash as a value nobody supplied.
// The row now carries `utype: "tri_boolean"` with CB's Yes/No/Unknown options,
// and the page reads it: Unknown is an answer, and it says so.
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import {
  fakeApi,
  renderTrialMatches,
  trialDetail,
} from "../test/renderTrialMatches";
import type { TrialDetailField } from "./types";

const OPTIONS = [
  { value: "true", label: "Yes" },
  { value: "false", label: "No" },
  { value: "", label: "Unknown" },
];

const adequacyRow = (uvalue: unknown): TrialDetailField => ({
  name: "hepaticAdequacyRequired",
  label: "Hepatic Adequacy",
  type: "boolean",
  value: null,
  ufield: "hepaticAdequacyStatus",
  upatientField: "hepatic_adequacy_status",
  utype: "tri_boolean",
  uoptions: OPTIONS,
  uvalue,
  matchingType: "unknown",
});

const openDetail = async (fields: TrialDetailField[]) => {
  const api = fakeApi();
  api.setDetail(
    trialDetail(1, {
      details: { trialEligibilityAttributes: fields },
    } as never),
  );
  renderTrialMatches(api, {});
  const cards = await screen.findAllByRole("button", { name: "View Trial" });
  await userEvent.click(cards[0]);
  await screen.findByRole("heading", { level: 1, name: "Trial 1" });
};

/** The row's PATIENT cell ("Your Value"); the trial side may hold a dash. */
const patientCell = (label: string) => {
  const row = screen
    .getByText(label, { selector: ".exact-elig__label" })
    .closest(".exact-elig__row");
  if (row == null) throw new Error(`no eligibility row for ${label}`);
  const cell = (row as HTMLElement).querySelector('.exact-elig__cell[data-col="yours"]');
  if (cell == null) throw new Error(`no patient cell for ${label}`);
  return within(cell as HTMLElement);
};

describe("tri-state adequacy in the eligibility table", () => {
  it.each([
    [true, "Yes"],
    [false, "No"],
    [null, "Unknown"],
  ])("renders the %s answer as %s", async (uvalue, expected) => {
    await openDetail([adequacyRow(uvalue)]);

    expect(patientCell("Hepatic Adequacy").getByText(expected)).toBeInTheDocument();
  });

  it("does not turn an Unknown answer into the not-supplied dash", async () => {
    await openDetail([adequacyRow(null)]);

    const cell = patientCell("Hepatic Adequacy");
    expect(cell.getByText("Unknown")).toBeInTheDocument();
    expect(cell.queryByText("—")).toBeNull();
  });

  it("keeps the dash for a plain boolean row nobody answered", async () => {
    // The rule is the row's TYPE, not its field name: other optional booleans
    // with an absent value still read as "not supplied".
    await openDetail([
      {
        name: "someOptionalBooleanRequired",
        label: "Some Optional Criterion",
        type: "boolean",
        value: null,
        ufield: "some_optional_boolean",
        utype: "boolean",
        uoptions: null,
        uvalue: null,
        matchingType: "matched",
      },
    ]);

    expect(patientCell("Some Optional Criterion").getByText("—")).toBeInTheDocument();
  });
});
