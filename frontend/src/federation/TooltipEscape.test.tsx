import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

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

  it("lets Escape close the filter when the tooltip is scrolled off-screen", async () => {
    renderTrialMatches(fakeApi());
    await screen.findByRole("button", { name: "Export CSV" });
    const filterButton = screen.getByRole("button", { name: /Filter Results/ });
    await userEvent.click(filterButton);
    const details = screen
      .getByText("Trial purpose")
      .closest(".exact-filter")!
      .querySelector("details")!;
    await userEvent.click(details.querySelector("summary")!);
    expect(details.open).toBe(true);
    // Clear the Filter Results tooltip so only the off-screen Export help is open.
    await userEvent.unhover(filterButton);
    act(() => filterButton.blur());
    await new Promise((r) => setTimeout(r, 200));

    const exportButton = screen.getByRole("button", { name: "Export CSV" });
    const tip = document.getElementById(exportButton.getAttribute("aria-describedby")!)!;
    await userEvent.keyboard("{Shift}");
    act(() => exportButton.focus());
    expect(tip).toHaveClass("is-open");
    const spy = vi
      .spyOn(exportButton.closest(".exact-action-tip")!, "getBoundingClientRect")
      .mockReturnValue(new DOMRect(0, -50, 20, 20));
    act(() => window.dispatchEvent(new Event("scroll")));
    expect(tip).not.toBeVisible();

    await userEvent.keyboard("{Escape}");
    expect(tip).not.toHaveClass("is-open");
    expect(details.open).toBe(false);
    spy.mockRestore();
  });
});
