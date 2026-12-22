import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { fakeApi, renderTrialMatches } from "../test/renderTrialMatches";

describe("tooltip Escape precedence", () => {
  it("dismisses the tooltip without closing the open Trial purpose filter", async () => {
    renderTrialMatches(fakeApi());
    await screen.findByRole("button", { name: "Export CSV" });
    await userEvent.click(screen.getByRole("button", { name: /Filter Results/ }));
    const details = screen
      .getByText("Trial purpose")
      .closest(".exact-filter")!
      .querySelector("details")!;
    await userEvent.click(details.querySelector("summary")!);
    expect(details.open).toBe(true);

    const exportButton = screen.getByRole("button", { name: "Export CSV" });
    const tip = document.getElementById(exportButton.getAttribute("aria-describedby")!)!;
    await userEvent.keyboard("{Shift}");
    act(() => exportButton.focus());
    expect(tip).toHaveClass("is-open");

    await userEvent.keyboard("{Escape}");
    expect(tip).not.toHaveClass("is-open");
    expect(exportButton).toHaveFocus();
    expect(details.open).toBe(true);
  });
});
