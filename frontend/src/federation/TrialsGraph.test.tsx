/** "Explore Trials" — the panel, and when it asks for anything.
 *
 *  The graph costs a second full matcher run over the same search, so the
 *  test that matters most is the one about NOT fetching it.
 */
import { describe, expect, it, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { fakeApi, fakeState, renderTrialMatches, trial } from "../test/renderTrialMatches";
import { BAND_LABEL_COLOR, bandLabel } from "./graphLayout";

const graphRequests = (api: ReturnType<typeof fakeApi>) =>
  api.requests.filter((r) => r.url.includes("/trials-graph/graph/"));

describe("Explore Trials", () => {
  it("asks for nothing until the reader opens it", async () => {
    const api = fakeApi();
    renderTrialMatches(api);
    await waitFor(() => expect(api.listRequests().length).toBeGreaterThan(0));

    expect(graphRequests(api)).toHaveLength(0);

    await userEvent.click(screen.getByRole("button", { name: "Explore Trials" }));
    await waitFor(() => expect(graphRequests(api).length).toBe(1));
    // POST, because the patient travels in a body and the GET form is
    // reachable only where `?person_id=` is allowed.
    expect(graphRequests(api)[0].method).toBe("post");
  });

  it("shows each trial with the requirements it asks about", async () => {
    const api = fakeApi();
    renderTrialMatches(api);
    await waitFor(() => expect(api.listRequests().length).toBeGreaterThan(0));
    await userEvent.click(screen.getByRole("button", { name: "Explore Trials" }));

    await screen.findByText(/Which requirements you meet/);
    // The text list carries the same content as the picture, which is what a
    // screen reader and a narrow window get.
    await screen.findByText(/Met: Disease/);
    await screen.findByText(/Not known: ECOG/);
  });

  it("paints every band label in its text tone, not the nodes' (#562)", async () => {
    // `contrast.test.ts` measures `BAND_LABEL_COLOR`; this pins that the
    // labels are actually drawn with it. A label pointed back at the verdict
    // token (`STATUS_COLOR`) reads at 3.30:1 / 2.15:1 as text. All five
    // statuses, because a new band drawn in the node colour fails the same way
    // the original three did.
    const api = fakeApi();
    api.setGraph([
      {
        trialId: 1,
        match: {
          matched: [{ patientField: "disease", label: "Disease" }],
          missing: [{ patientField: "ecog", label: "ECOG" }],
          notMatched: [{ patientField: "age", label: "Age" }],
          answeredReview: [{ patientField: "hepaticAdequacyStatus", label: "Hepatic adequacy" }],
          notEvaluated: [{ patientField: "plateletCount", label: "Platelets" }],
        },
      },
    ]);
    renderTrialMatches(api);
    await waitFor(() => expect(api.listRequests().length).toBeGreaterThan(0));
    await userEvent.click(screen.getByRole("button", { name: "Explore Trials" }));
    await screen.findByText(/Which requirements you meet/);

    for (const status of [
      "matched",
      "missing",
      "answeredReview",
      "notEvaluated",
      "notMatched",
    ] as const) {
      const label = screen
        .getAllByText(bandLabel(status))
        .find((el) => el.tagName.toLowerCase() === "text");
      expect(label, `${status} band label`).toBeDefined();
      expect(label!.getAttribute("fill")).toBe(BAND_LABEL_COLOR[status]);
    }
  });

  it("lists only the bands the payload carries (#794)", async () => {
    // The default fake graph is a three-bucket payload. A swatch for a band it
    // cannot fill reads as "you have none of these" rather than "this host
    // cannot say", so the two newer bands must not appear at all.
    const api = fakeApi();
    renderTrialMatches(api);
    await waitFor(() => expect(api.listRequests().length).toBeGreaterThan(0));
    await userEvent.click(screen.getByRole("button", { name: "Explore Trials" }));
    await screen.findByText(/Which requirements you meet/);

    expect(screen.queryByText("Awaiting review")).toBeNull();
    expect(screen.queryByText("Not evaluated")).toBeNull();
    // The three it does carry are there, so the assertion above is not passing
    // on an empty legend.
    expect(screen.getAllByText("Met").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Not known").length).toBeGreaterThan(0);
  });

  it("draws an answered No and an unevaluable threshold, never as missing (#794)", async () => {
    // The two buckets an older payload never carried. Dropped silently was the
    // defect: the criterion vanished from the picture while the trial page
    // showed the answer.
    const api = fakeApi();
    api.setGraph([
      {
        trialId: 1,
        match: {
          matched: [],
          missing: [],
          notMatched: [],
          answeredReview: [
            { patientField: "hepaticAdequacyStatus", label: "Hepatic adequacy" },
          ],
          notEvaluated: [{ patientField: "plateletCountMin", label: "Platelets" }],
          // EXACT's own sixth bucket, never sent by CB.
          systemUnavailable: [{ patientField: "her2Status", label: "HER2" }],
        },
      },
    ]);
    renderTrialMatches(api);
    await waitFor(() => expect(api.listRequests().length).toBeGreaterThan(0));
    await userEvent.click(screen.getByRole("button", { name: "Explore Trials" }));
    await screen.findByText(/Which requirements you meet/);

    // Present, in their own bands…
    await screen.findByText("Awaiting review: Hepatic adequacy");
    // …including EXACT's own unavailable row, which shares that band, in the
    // same label order the SVG draws.
    await screen.findByText("Not evaluated: HER2, Platelets");
    // Both bands reach the legend, not just the rows.
    expect(screen.getAllByText("Awaiting review").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Not evaluated").length).toBeGreaterThan(0);
    // …and never offered as something to fill in.
    expect(screen.queryByText("Not known: Hepatic adequacy")).toBeNull();
    expect(screen.queryByText("Not known: Platelets")).toBeNull();
    expect(screen.queryByText(/Not met: Platelets/)).toBeNull();
  });

  it("opens the trial's detail page from the map", async () => {
    const api = fakeApi();
    renderTrialMatches(api);
    await waitFor(() => expect(api.listRequests().length).toBeGreaterThan(0));
    await userEvent.click(screen.getByRole("button", { name: "Explore Trials" }));

    const link = await screen.findByRole("button", { name: "Trial 1" });
    await userEvent.click(link);

    await screen.findByText("Back to all trials");
  });

  it("says there is nothing to explore rather than drawing an empty map", async () => {
    const api = fakeApi({ results: [], count: 0, itemsTotalCount: 0 });
    renderTrialMatches(api);
    await waitFor(() => expect(api.listRequests().length).toBeGreaterThan(0));
    await userEvent.click(screen.getByRole("button", { name: "Explore Trials" }));

    await screen.findByText(/nothing to explore yet/);
  });

  it("says so when the map cannot be built", async () => {
    const api = fakeApi();
    renderTrialMatches(api);
    await waitFor(() => expect(api.listRequests().length).toBeGreaterThan(0));
    api.failNextWith(500);

    await userEvent.click(screen.getByRole("button", { name: "Explore Trials" }));
    await screen.findByRole("alert");
  });
});

describe("Explore Trials — the text beneath the picture", () => {
  it("describes each trial by ITS answers, not by the banding", async () => {
    // A node is banded by its worst answer across every trial on screen, which
    // is right for the picture. Printed under one trial it would say "Not met:
    // ECOG" beneath a trial whose ECOG the patient does meet.
    const api = fakeApi({ results: [trial(1), trial(2)] });
    api.setGraph([
      {
        trialId: 1,
        match: { matched: [{ patientField: "ecog", label: "ECOG" }], missing: [], notMatched: [] },
      },
      {
        trialId: 2,
        match: { matched: [], missing: [], notMatched: [{ patientField: "ecog", label: "ECOG" }] },
      },
    ]);
    renderTrialMatches(api);
    await waitFor(() => expect(api.listRequests().length).toBeGreaterThan(0));
    await userEvent.click(screen.getByRole("button", { name: "Explore Trials" }));

    // Trial 1 met it; trial 2 did not. Both lines exist.
    await screen.findByText("Met: ECOG");
    await screen.findByText("Not met: ECOG");
  });
});

describe("Explore Trials on a state tab", () => {
  it("draws the bookmarks rather than the whole corpus", async () => {
    // Favorites narrows by `trial_ids` alone — its `type` is undefined — so a
    // graph request without them answers with everything, under a tab that
    // says Favorites.
    const api = fakeApi();
    renderTrialMatches(api, { state: fakeState({ favorites: ["1"] }).adapter });
    await waitFor(() => expect(api.listRequests().length).toBeGreaterThan(0));

    await userEvent.click(await screen.findByRole("button", { name: /^Favorites/ }));
    await waitFor(() =>
      expect(api.listRequests().at(-1)?.body).toMatchObject({ trial_ids: ["1"] }),
    );

    await userEvent.click(screen.getByRole("button", { name: "Explore Trials" }));
    await waitFor(() => expect(graphRequests(api).length).toBe(1));
    expect(graphRequests(api)[0].body).toMatchObject({ trial_ids: ["1"] });
  });
});

describe("Explore Trials when the saved ids are unavailable", () => {
  it("refuses rather than mapping the whole corpus under a state tab", async () => {
    // With no ids the graph's cache key is the default tab's key, so a query
    // that is merely disabled still lets react-query hand back the cached
    // whole-corpus map under a tab that says "Favorites" — or, with nothing
    // cached, sit on "Building the map…" for ever.
    const api = fakeApi();
    const state = fakeState({
      overrides: {
        listFavoriteIds: vi.fn(async () => {
          throw new Error("promop unreachable");
        }),
      },
    });
    renderTrialMatches(api, { state: state.adapter });
    await waitFor(() => expect(api.listRequests().length).toBeGreaterThan(0));

    // Build a cached map on the default tab first, so there is something to
    // hand back wrongly.
    await userEvent.click(screen.getByRole("button", { name: "Explore Trials" }));
    await screen.findByText(/Which requirements you meet/);
    await userEvent.click(screen.getByRole("button", { name: "Close" }));

    await userEvent.click(await screen.findByRole("button", { name: /^Favorites/ }));

    const explore = screen.getByRole("button", { name: "Explore Trials" });
    await waitFor(() => expect(explore).toBeDisabled());
    expect(explore).toHaveAccessibleDescription(expect.stringContaining("aren't available"));
    expect(screen.queryByText(/Which requirements you meet/)).toBeNull();
  });
});
