import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ActionTooltip } from "./bits";

afterEach(() => vi.restoreAllMocks());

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


describe("ActionTooltip clipping", () => {
  it("hides the box when a scrollable ancestor clips the trigger", async () => {
    render(
      <div data-testid="clipper" style={{ overflowY: "auto", height: 100 }}>
        <ActionTooltip text="Outcome help">
          {(id) => <button aria-describedby={id}>More information</button>}
        </ActionTooltip>
      </div>,
    );
    const button = screen.getByRole("button", { name: "More information" });
    const clipper = screen.getByTestId("clipper");
    const wrap = button.closest(".exact-action-tip") as HTMLElement;
    const tip = document.getElementById(button.getAttribute("aria-describedby")!)!;

    await userEvent.keyboard("{Shift}");
    act(() => button.focus());
    expect(tip).toHaveClass("is-open");

    vi.spyOn(clipper, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 200, 100));
    vi.spyOn(wrap, "getBoundingClientRect").mockReturnValue(new DOMRect(10, -30, 20, 20));
    act(() => window.dispatchEvent(new Event("scroll")));
    expect(tip.style.visibility).toBe("hidden");
  });

  it("keeps the box visible while the trigger is still inside the scroll container", async () => {
    render(
      <div data-testid="clipper" style={{ overflowY: "auto", height: 100 }}>
        <ActionTooltip text="Outcome help">
          {(id) => <button aria-describedby={id}>More information</button>}
        </ActionTooltip>
      </div>,
    );
    const button = screen.getByRole("button", { name: "More information" });
    const clipper = screen.getByTestId("clipper");
    const wrap = button.closest(".exact-action-tip") as HTMLElement;
    const tip = document.getElementById(button.getAttribute("aria-describedby")!)!;
    vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(1024);
    vi.spyOn(document.documentElement, "clientHeight", "get").mockReturnValue(768);

    await userEvent.keyboard("{Shift}");
    act(() => button.focus());
    vi.spyOn(clipper, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 200, 100));
    vi.spyOn(wrap, "getBoundingClientRect").mockReturnValue(new DOMRect(10, 20, 20, 20));
    act(() => window.dispatchEvent(new Event("scroll")));
    expect(tip.style.visibility).toBe("");
  });
});
