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
      <div data-testid="clipper" style={{ overflowY: "auto", height: 200 }}>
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
    expect(tip).toHaveClass("is-open");

    // Trigger is inside the viewport (0..768) but scrolled above the 100..300
    // clipping container: only the ancestor check can hide it.
    vi.spyOn(clipper, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 100, 200, 200));
    vi.spyOn(wrap, "getBoundingClientRect").mockReturnValue(new DOMRect(10, 50, 20, 20));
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


describe("ActionTooltip fixed dialog boundaries", () => {
  it("does not treat an outer host overflow as clipping a fixed dialog", async () => {
    render(
      <div data-testid="host" style={{ overflowY: "auto", height: 100 }}>
        <div style={{ position: "fixed" }}>
          <ActionTooltip text="Outcome help">
            {(id) => <button aria-describedby={id}>More information</button>}
          </ActionTooltip>
        </div>
      </div>,
    );
    const button = screen.getByRole("button", { name: "More information" });
    const host = screen.getByTestId("host");
    const wrap = button.closest(".exact-action-tip") as HTMLElement;
    const tip = document.getElementById(button.getAttribute("aria-describedby")!)!;
    vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(1024);
    vi.spyOn(document.documentElement, "clientHeight", "get").mockReturnValue(768);

    await userEvent.keyboard("{Shift}");
    act(() => button.focus());
    vi.spyOn(host, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 100, 100));
    vi.spyOn(wrap, "getBoundingClientRect").mockReturnValue(new DOMRect(10, 200, 20, 20));
    act(() => window.dispatchEvent(new Event("scroll")));
    expect(tip.style.visibility).toBe("");
  });
});


describe("ActionTooltip fixed dialog anchored to a transformed host", () => {
  it("still hides when the transformed host clips the fixed dialog", async () => {
    render(
      <div data-testid="host" style={{ overflowY: "auto", height: 100, transform: "translateZ(0)" }}>
        <div style={{ position: "fixed" }}>
          <ActionTooltip text="Outcome help">
            {(id) => <button aria-describedby={id}>More information</button>}
          </ActionTooltip>
        </div>
      </div>,
    );
    const button = screen.getByRole("button", { name: "More information" });
    const host = screen.getByTestId("host");
    const wrap = button.closest(".exact-action-tip") as HTMLElement;
    const tip = document.getElementById(button.getAttribute("aria-describedby")!)!;
    vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(1024);
    vi.spyOn(document.documentElement, "clientHeight", "get").mockReturnValue(768);

    await userEvent.keyboard("{Shift}");
    act(() => button.focus());
    vi.spyOn(host, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 100, 100));
    vi.spyOn(wrap, "getBoundingClientRect").mockReturnValue(new DOMRect(10, 200, 20, 20));
    act(() => window.dispatchEvent(new Event("scroll")));
    expect(tip.style.visibility).toBe("hidden");
  });
});


describe("ActionTooltip fixed dialog clipping boundaries", () => {
  it("skips overflow wrappers between a fixed dialog and its transformed anchor", async () => {
    render(
      <div data-testid="host" style={{ overflowY: "auto", height: 200, transform: "translateZ(0)" }}>
        <div data-testid="wrapper" style={{ overflowY: "auto", height: 100 }}>
          <div style={{ position: "fixed" }}>
            <ActionTooltip text="Outcome help">
              {(id) => <button aria-describedby={id}>More information</button>}
            </ActionTooltip>
          </div>
        </div>
      </div>,
    );
    const button = screen.getByRole("button", { name: "More information" });
    const host = screen.getByTestId("host");
    const wrapper = screen.getByTestId("wrapper");
    const wrap = button.closest(".exact-action-tip") as HTMLElement;
    const tip = document.getElementById(button.getAttribute("aria-describedby")!)!;
    vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(1024);
    vi.spyOn(document.documentElement, "clientHeight", "get").mockReturnValue(768);

    await userEvent.keyboard("{Shift}");
    act(() => button.focus());
    vi.spyOn(host, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 200, 200));
    vi.spyOn(wrapper, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 100, 100));
    // Outside the wrapper but inside the transformed host and the viewport.
    vi.spyOn(wrap, "getBoundingClientRect").mockReturnValue(new DOMRect(10, 150, 20, 20));
    act(() => window.dispatchEvent(new Event("scroll")));
    expect(tip.style.visibility).toBe("");
  });

  it("does not treat will-change: transform-origin as a fixed containing block", async () => {
    render(
      <div data-testid="host" style={{ overflowY: "auto", height: 100, willChange: "transform-origin" }}>
        <div style={{ position: "fixed" }}>
          <ActionTooltip text="Outcome help">
            {(id) => <button aria-describedby={id}>More information</button>}
          </ActionTooltip>
        </div>
      </div>,
    );
    const button = screen.getByRole("button", { name: "More information" });
    const host = screen.getByTestId("host");
    const wrap = button.closest(".exact-action-tip") as HTMLElement;
    const tip = document.getElementById(button.getAttribute("aria-describedby")!)!;
    vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(1024);
    vi.spyOn(document.documentElement, "clientHeight", "get").mockReturnValue(768);

    await userEvent.keyboard("{Shift}");
    act(() => button.focus());
    vi.spyOn(host, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 100, 100));
    vi.spyOn(wrap, "getBoundingClientRect").mockReturnValue(new DOMRect(10, 200, 20, 20));
    act(() => window.dispatchEvent(new Event("scroll")));
    expect(tip.style.visibility).toBe("");
  });
});


describe("ActionTooltip hidden box keyboard handling", () => {
  it("leaves scroll keys to the dialog while the box is clipped", async () => {
    render(
      <div data-testid="clipper" style={{ overflowY: "auto", height: 200 }}>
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
    vi.spyOn(clipper, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 100, 200, 200));
    vi.spyOn(wrap, "getBoundingClientRect").mockReturnValue(new DOMRect(10, 50, 20, 20));
    act(() => window.dispatchEvent(new Event("scroll")));
    expect(tip.style.visibility).toBe("hidden");

    Object.defineProperty(tip, "scrollHeight", { configurable: true, value: 500 });
    Object.defineProperty(tip, "clientHeight", { configurable: true, value: 100 });
    const ev = new KeyboardEvent("keydown", {
      key: "ArrowDown",
      bubbles: true,
      cancelable: true,
    });
    act(() => button.dispatchEvent(ev));
    expect(ev.defaultPrevented).toBe(false);
    expect(tip.scrollTop).toBe(0);
  });
});

describe("ActionTooltip container-type anchoring", () => {
  it("clips a fixed dialog anchored by container-type", async () => {
    render(
      <div data-testid="host" style={{ overflowY: "auto", height: 100 }}>
        <div style={{ position: "fixed" }}>
          <ActionTooltip text="Outcome help">
            {(id) => <button aria-describedby={id}>More information</button>}
          </ActionTooltip>
        </div>
      </div>,
    );
    const button = screen.getByRole("button", { name: "More information" });
    const host = screen.getByTestId("host");
    host.style.setProperty("container-type", "inline-size");
    const wrap = button.closest(".exact-action-tip") as HTMLElement;
    const tip = document.getElementById(button.getAttribute("aria-describedby")!)!;
    vi.spyOn(document.documentElement, "clientWidth", "get").mockReturnValue(1024);
    vi.spyOn(document.documentElement, "clientHeight", "get").mockReturnValue(768);

    await userEvent.keyboard("{Shift}");
    act(() => button.focus());
    vi.spyOn(host, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 100, 100));
    vi.spyOn(wrap, "getBoundingClientRect").mockReturnValue(new DOMRect(10, 200, 20, 20));
    act(() => window.dispatchEvent(new Event("scroll")));
    expect(tip.style.visibility).toBe("hidden");
  });
});
