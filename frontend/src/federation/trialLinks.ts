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
