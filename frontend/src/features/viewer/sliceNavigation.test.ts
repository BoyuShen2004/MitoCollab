import { describe, expect, it } from "vitest";
import { isViewerTypingTarget, sliceStepForKey } from "./sliceNavigation";

describe("slice navigation keys", () => {
  it.each([
    ["a", "KeyA", -1], ["d", "KeyD", 1],
    ["A", "KeyA", -1], ["D", "KeyD", 1],
    ["Process", "KeyA", -1], ["Process", "KeyD", 1],
    ["PageUp", "PageUp", -1], ["PageDown", "PageDown", 1],
    ["ArrowRight", "ArrowRight", 0],
  ])("handles %s (%s) outside text fields", (key, code, expected) => {
    expect(sliceStepForKey(new KeyboardEvent("keydown", { key, code }))).toBe(expected);
  });

  it.each(["ctrlKey", "metaKey", "altKey"])("leaves %s+D to browser/tool shortcuts", (modifier) => {
    expect(sliceStepForKey(new KeyboardEvent("keydown", { key: "d", code: "KeyD", [modifier]: true }))).toBe(0);
  });

  it.each(["input", "textarea", "select"])("protects %s typing", (tag) => {
    expect(isViewerTypingTarget(document.createElement(tag))).toBe(true);
  });

  it("protects text inside contenteditable fields", () => {
    const field = document.createElement("div");
    field.setAttribute("contenteditable", "true");
    const child = field.appendChild(document.createElement("span"));
    expect(isViewerTypingTarget(child)).toBe(true);
    expect(isViewerTypingTarget(document.body)).toBe(false);
  });
});
