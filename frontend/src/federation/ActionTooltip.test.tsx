import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { ActionTooltip } from "./bits";

describe("ActionTooltip Escape handling", () => {
  it("dismisses both a focused tooltip and a hover-opened one with one Escape", async () => {
    render(
      <>
        <ActionTooltip text="Explore help">
          {(id) => <button aria-describedby={id}>Explore Trials</button>}
        </ActionTooltip>
        <ActionTooltip text="Export help">
          {(id) => <button aria-describedby={id}>Export CSV</button>}
        </ActionTooltip>
      </>,
    );
    const first = screen.getByRole("button", { name: "Explore Trials" });
    const second = screen.getByRole("button", { name: "Export CSV" });
    const box = (el: HTMLElement) =>
      document.getElementById(el.getAttribute("aria-describedby")!)!;

    await userEvent.keyboard("{Shift}");
    act(() => first.focus());
    await userEvent.hover(second);
    expect(box(first)).toHaveClass("is-open");
    expect(box(second)).toHaveClass("is-open");

    await userEvent.keyboard("{Escape}");
    expect(box(first)).not.toHaveClass("is-open");
    expect(box(second)).not.toHaveClass("is-open");
  });
});
