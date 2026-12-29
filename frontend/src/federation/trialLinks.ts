import type { MouseEvent } from "react";

/** Whether a link click should be handled as in-app navigation.
 *
 *  Modified clicks and non-primary buttons belong to the browser: they open
 *  the href in another tab/window or show the link menu. */
export function isUnmodifiedPrimaryClick(event: {
  button: number;
  altKey: boolean;
  ctrlKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
}): boolean {
  return (
    event.button === 0 &&
    !event.altKey &&
    !event.ctrlKey &&
    !event.metaKey &&
    !event.shiftKey
  );
}

/** Click handler for a trial `<a href>`: a plain left click opens the trial
 *  in-app, anything else is left to the browser. It never reaches the card
 *  around the link, so a modified click does not also select the trial. */
export function handleTrialLinkClick(
  event: MouseEvent<HTMLAnchorElement>,
  select: () => void,
): void {
  event.stopPropagation();
  if (!isUnmodifiedPrimaryClick(event)) return;
  event.preventDefault();
  select();
}
