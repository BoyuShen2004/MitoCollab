/** Layer navigation uses physical A/D keys, independent of Caps Lock or IME. */
export function sliceStepForKey(event: Pick<KeyboardEvent, "key" | "code" | "ctrlKey" | "metaKey" | "altKey">): number {
  if (event.ctrlKey || event.metaKey || event.altKey) return 0;
  if (event.code === "KeyA" || event.key.toLowerCase() === "a" || event.key === "PageUp") return -1;
  if (event.code === "KeyD" || event.key.toLowerCase() === "d" || event.key === "PageDown") return 1;
  return 0;
}

/** Navigation must not consume letters while the annotator is typing. */
export function isViewerTypingTarget(target: EventTarget | null): boolean {
  return target instanceof HTMLElement && (
    target.isContentEditable ||
    Boolean(target.closest('input, textarea, select, [role="textbox"], [contenteditable]:not([contenteditable="false"])'))
  );
}
