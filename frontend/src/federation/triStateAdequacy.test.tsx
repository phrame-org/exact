// The qualitative adequacy answers render as Yes / No / Unknown (#788).
//
// cb#5986 made them tri-state patient facts. The trial-details row used to be a
// plain boolean, so Unknown painted the same dash as a value nobody supplied.
// The row now carries `utype: "tri_boolean"` with CB's Yes/No/Unknown options,
// and the page reads it: Unknown is an answer, and it says so.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import {
  fakeApi,
  fakeState,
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

const openDetail = async (
  fields: TrialDetailField[],
  state: ReturnType<typeof fakeState> | null = null,
) => {
  const api = fakeApi();
  api.setDetail(
    trialDetail(1, {
      details: { trialEligibilityAttributes: fields },
    } as never),
  );
  renderTrialMatches(api, state ? { state: state.adapter } : {});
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

  it("offers Unknown, not a dash, inside the pencil too", async () => {
    // The editor replaces the value while it is open, so the same answer must
    // keep its name there. The empty option still saves `null`: Unknown and
    // "cleared" are one column value, and pretending otherwise would invent a
    // distinction the record does not carry.
    const state = fakeState({
      writable: {
        hepatic_adequacy_status: {
          kind: "direct",
          writable: true,
          value_kind: "boolean",
        },
      },
    });
    await openDetail([adequacyRow(null)], state);

    await userEvent.click(
      await screen.findByRole("button", { name: "Edit Hepatic Adequacy" }),
    );
    const select = screen.getByRole("combobox", { name: "Hepatic Adequacy" });
    const empty = within(select).getByRole("option", {
      name: "Unknown",
    }) as HTMLOptionElement;
    expect(empty.value).toBe("");
    expect(within(select).queryByRole("option", { name: "—" })).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(state.record.hepatic_adequacy_status).toBeNull(),
    );
  });
});
