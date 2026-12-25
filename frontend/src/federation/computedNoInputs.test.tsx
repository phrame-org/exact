import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  fakeApi,
  fakeState,
  renderTrialMatches,
  trialDetail,
} from "../test/renderTrialMatches";
import type { TrialDetailField } from "./types";
import type { WritableFields } from "./writable";

const computedEntry: WritableFields[string] = {
  kind: "computed",
  writable: false,
  inputs: [],
  reason: "Computed from diagnosis facts; no record column to edit.",
};

const syntheticWritable = (): WritableFields => ({
  synthetic_derived: computedEntry,
});

const derivedRow = (over: Partial<TrialDetailField> = {}): TrialDetailField => ({
  name: "syntheticDerivedRequired",
  label: "Synthetic Derived",
  type: "boolean",
  value: true,
  ufield: "syntheticDerived",
  upatientField: "synthetic_derived",
  ureadonly: true,
  upatientRecomputed: false,
  uvalue: null,
  utype: "boolean",
  matchingType: "unknown",
  ...over,
});

const detailWith = (fields: TrialDetailField[]) =>
  trialDetail(1, {
    details: { trialEligibilityAttributes: fields },
  } as never);

const openDetail = async () => {
  const cards = await screen.findAllByRole("button", { name: "View Trial" });
  await userEvent.click(cards[0]);
  await screen.findByText("Back to all trials");
};

const rowFor = (label: string) =>
  screen.getByText(label).closest(".exact-elig__row") as HTMLElement;

describe("computed descriptor entries with no inputs", () => {
  it("presents an unrecorded value as Unknown with a patient-facing note and no edit control", async () => {
    const api = fakeApi();
    api.setDetail(detailWith([derivedRow({ uvalue: null })]));
    renderTrialMatches(api, {
      state: fakeState({ writable: syntheticWritable() }).adapter,
    });
    await openDetail();

    const row = rowFor("Synthetic Derived");
    expect(within(row).getByText("Unknown")).toBeInTheDocument();
    expect(within(row).getByRole("note")).toHaveTextContent(
      "Not recorded in your health record yet",
    );
    expect(within(row).queryByText("—")).toBeNull();
    expect(within(row).queryByText(/Computed from diagnosis facts/)).toBeNull();
    expect(within(row).queryByRole("button")).toBeNull();
  });

  it("prefers descriptor patient_copy for known and unknown values", async () => {
    const withCopy = {
      ...computedEntry,
      reason: "Integrator reason that must not be shown.",
      patient_copy: {
        known: "Descriptor known copy.",
        unknown: "Descriptor unknown copy.",
      },
    };
    for (const [uvalue, expected] of [
      [7, "Descriptor known copy."],
      [null, "Descriptor unknown copy."],
    ] as const) {
      const api = fakeApi();
      api.setDetail(
        detailWith([
          derivedRow({
            uvalue,
            utype: uvalue == null ? "boolean" : "int",
          }),
        ]),
      );
      const rendered = renderTrialMatches(api, {
        state: fakeState({
          writable: { synthetic_derived: withCopy },
        }).adapter,
      });
      await openDetail();

      const row = rowFor("Synthetic Derived");
      expect(within(row).getByText(expected)).toBeInTheDocument();
      expect(within(row).queryByText(/Integrator reason/)).toBeNull();
      if (uvalue == null) {
        expect(within(row).getByText("Unknown")).toBeInTheDocument();
      } else {
        expect(within(row).getByText("7")).toBeInTheDocument();
      }
      rendered.unmount();
    }
  });

  it("resolves an inverted compat row through promopField bindings", async () => {
    // CB's compat descriptor adds the plasmaCellLeukemia binding for the
    // trial attribute (federation_compat_views._with_trial_attribute_bindings);
    // the raw PROMOP fixture does not carry that CB-side alias.
    const plasmaEntry = {
      ...computedEntry,
      bindings: ["plasmaCellLeukemia"],
      patient_copy: {
        known: "Based on your diagnosis record. This is not edited here.",
        unknown: "Not recorded in your diagnosis yet",
      },
    };
    for (const [uvalue, expected, note] of [
      [false, "No", "Based on your diagnosis record. This is not edited here."],
      [null, "Unknown", "Not recorded in your diagnosis yet"],
    ] as const) {
      const api = fakeApi();
      api.setDetail(
        detailWith([
          derivedRow({
            name: "noPlasmaCellLeukemiaRequired",
            label: "No Plasma Cell Leukemia",
            ufield: "noPlasmaCellLeukemia",
            upatientField: null,
            promopField: "plasmaCellLeukemia",
            uvalue,
            utype: "tri_boolean",
          }),
        ]),
      );
      const slot = vi.fn(() => null);
      const rendered = renderTrialMatches(api, {
        state: fakeState({
          writable: { plasma_cell_leukemia: plasmaEntry },
        }).adapter,
        renderFieldEditor: slot,
      });
      await openDetail();

      const row = rowFor("No Plasma Cell Leukemia");
      expect(within(row).getByText(expected)).toBeInTheDocument();
      expect(within(row).getByRole("note")).toHaveTextContent(note);
      expect(within(row).queryByRole("button")).toBeNull();
      expect(slot).toHaveBeenCalledWith(
        expect.objectContaining({
          field: "noPlasmaCellLeukemia",
          value: uvalue,
          entry: plasmaEntry,
        }),
      );
      rendered.unmount();
    }
  });

  it("keeps canonical descriptor precedence over a computed display binding", async () => {
    const directEntry = {
      kind: "direct",
      writable: true,
      target: "patient_record",
      value_kind: "number",
    };
    const computedBindingEntry = {
      kind: "computed",
      writable: false,
      inputs: [],
      bindings: ["promopAlias"],
    };
    const api = fakeApi();
    api.setDetail(
      detailWith([
        derivedRow({
          label: "Canonical Field",
          upatientField: "canonical_field",
          promopField: "promopAlias",
          ufield: "promopAlias",
          ureadonly: false,
          uvalue: 5,
          utype: "int",
        }),
      ]),
    );
    const slot = vi.fn(() => null);
    renderTrialMatches(api, {
      state: fakeState({
        writable: {
          canonical_field: directEntry,
          computed_binding_target: computedBindingEntry,
        },
      }).adapter,
      renderFieldEditor: slot,
    });
    await openDetail();

    const row = rowFor("Canonical Field");
    expect(within(row).queryByRole("note")).toBeNull();
    expect(within(row).getByRole("button", { name: "Edit Canonical Field" })).toBeInTheDocument();
    expect(slot).toHaveBeenCalledWith(
      expect.objectContaining({ entry: directEntry }),
    );
  });

  it("presents a known value with patient-side units and the derived note", async () => {
    const api = fakeApi();
    api.setDetail(
      detailWith([
        derivedRow({
          uvalue: 5,
          utype: "int",
          uunits: "µmol/L",
          units: "mg/dL",
        }),
      ]),
    );
    renderTrialMatches(api, {
      state: fakeState({ writable: syntheticWritable() }).adapter,
    });
    await openDetail();

    const row = rowFor("Synthetic Derived");
    const yours = row.querySelector('[data-col="yours"]') as HTMLElement;
    expect(within(yours).getByText("5")).toBeInTheDocument();
    expect(within(yours).getByText("µmol/L")).toBeInTheDocument();
    expect(within(yours).queryByText("mg/dL")).toBeNull();
    expect(within(yours).getByRole("note")).toHaveTextContent(
      "Based on your health record. This is not edited here.",
    );
    expect(within(yours).queryByText("Unknown")).toBeNull();
    expect(within(row).queryByRole("button")).toBeNull();
  });

  it("treats a recorded false or zero as known rather than missing", async () => {
    for (const value of [false, 0]) {
      const api = fakeApi();
      api.setDetail(
        detailWith([
          derivedRow({
            uvalue: value,
            utype: typeof value === "boolean" ? "boolean" : "int",
          }),
        ]),
      );
      const rendered = renderTrialMatches(api, {
        state: fakeState({ writable: syntheticWritable() }).adapter,
      });
      await openDetail();

      const row = rowFor("Synthetic Derived");
      expect(within(row).getByText(value === false ? "No" : "0")).toBeInTheDocument();
      expect(
        within(row).getByText("Based on your health record. This is not edited here."),
      ).toBeInTheDocument();
      expect(within(row).queryByText("Unknown")).toBeNull();
      rendered.unmount();
    }
  });

  it("treats a list with no displayable values as unrecorded", async () => {
    const api = fakeApi();
    api.setDetail(
      detailWith([
        derivedRow({
          uvalue: [null, ""],
          utype: "multiselect",
          uoptions: [{ value: "yes", label: "Yes" }],
        }),
      ]),
    );
    renderTrialMatches(api, {
      state: fakeState({ writable: syntheticWritable() }).adapter,
    });
    await openDetail();

    const row = rowFor("Synthetic Derived");
    expect(within(row).getByText("Unknown")).toBeInTheDocument();
    expect(within(row).getByText("Not recorded in your health record yet")).toBeInTheDocument();
    expect(within(row).queryByText("—")).toBeNull();
  });

  it("keeps a whitespace code recorded when its option resolves to a label", async () => {
    const api = fakeApi();
    api.setDetail(
      detailWith([
        derivedRow({
          uvalue: [" "],
          utype: "multiselect",
          uoptions: [{ value: " ", label: "Recorded label" }],
        }),
      ]),
    );
    renderTrialMatches(api, {
      state: fakeState({ writable: syntheticWritable() }).adapter,
    });
    await openDetail();

    const row = rowFor("Synthetic Derived");
    expect(within(row).getByText("Recorded label")).toBeInTheDocument();
    expect(
      within(row).getByText("Based on your health record. This is not edited here."),
    ).toBeInTheDocument();
    expect(within(row).queryByText("Unknown")).toBeNull();
  });

  it("passes value, patient units and descriptor entry to the host slot without a second query", async () => {
    const api = fakeApi();
    api.setDetail(
      detailWith([
        derivedRow({
          uvalue: 5,
          utype: "int",
          uunits: "µmol/L",
          units: "mg/dL",
        }),
      ]),
    );
    const slot = vi.fn(() => null);
    renderTrialMatches(api, {
      state: fakeState({ writable: syntheticWritable() }).adapter,
      renderFieldEditor: slot,
    });
    await openDetail();

    expect(slot).toHaveBeenCalledWith({
      field: "syntheticDerived",
      label: "Synthetic Derived",
      trialId: 1,
      value: 5,
      units: "µmol/L",
      entry: computedEntry,
    });
    // The host returned null, so EXACT's own patient-facing presentation stays.
    expect(
      screen.getByText("Based on your health record. This is not edited here."),
    ).toBeInTheDocument();
    expect(api.detailRequests()).toHaveLength(1);
  });

  it("lets the host own the computed presentation via the same slot", async () => {
    const api = fakeApi();
    api.setDetail(detailWith([derivedRow({ uvalue: null })]));
    const slot = vi.fn(() => <div data-testid="host-computed">Host computed row</div>);
    const owns = vi.fn(() => true);
    renderTrialMatches(api, {
      state: fakeState({ writable: syntheticWritable() }).adapter,
      renderFieldEditor: slot,
      fieldEditorOwnsValue: owns,
    });
    await openDetail();

    expect(owns).toHaveBeenCalledWith(
      expect.objectContaining({
        field: "syntheticDerived",
        value: null,
        entry: computedEntry,
      }),
    );
    expect(screen.getByTestId("host-computed")).toBeInTheDocument();
    expect(screen.queryByText("Not recorded in your health record yet")).toBeNull();
    expect(screen.queryByText("Unknown")).toBeNull();
  });
});
