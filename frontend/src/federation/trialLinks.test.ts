import { describe, expect, it } from "vitest";

import { isUnmodifiedPrimaryClick } from "./trialLinks";

const primaryClick = {
  button: 0,
  altKey: false,
  ctrlKey: false,
  metaKey: false,
  shiftKey: false,
};

describe("trial link click handling", () => {
  it("intercepts only an unmodified primary click", () => {
    expect(isUnmodifiedPrimaryClick(primaryClick)).toBe(true);
    expect(isUnmodifiedPrimaryClick({ ...primaryClick, altKey: true })).toBe(false);
    expect(isUnmodifiedPrimaryClick({ ...primaryClick, ctrlKey: true })).toBe(false);
    expect(isUnmodifiedPrimaryClick({ ...primaryClick, metaKey: true })).toBe(false);
    expect(isUnmodifiedPrimaryClick({ ...primaryClick, shiftKey: true })).toBe(false);
    expect(isUnmodifiedPrimaryClick({ ...primaryClick, button: 1 })).toBe(false);
    expect(isUnmodifiedPrimaryClick({ ...primaryClick, button: 2 })).toBe(false);
  });
});
