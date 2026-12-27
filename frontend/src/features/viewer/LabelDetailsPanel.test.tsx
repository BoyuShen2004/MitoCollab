import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { labelMeasurement, NOT_MEASURED } from "../../test/labelMeasurement";
import type { LabelDetailsEntry, LabelDetailsRun, OpenLabelDetails } from "./labelDetails";
import LabelDetailsPanel from "./LabelDetailsPanel";

const entry = (id: number, row = {}, outdated = false): LabelDetailsEntry => ({
  id, measurement: labelMeasurement(id, row), measuredAt: new Date(), outdated,
});
const handlers = { onShow: vi.fn(), onRemove: vi.fn(), onClear: vi.fn(), onClose: vi.fn() };
const opened = (id: number | null, rest: Partial<OpenLabelDetails> = {}): OpenLabelDetails =>
  ({ id, loading: false, error: null, notSaved: false, ...rest });
const mount = (entries: LabelDetailsEntry[], open = opened(entries[0]?.id ?? 5), unsaved = false) =>
  render(<LabelDetailsPanel open={open} entries={entries} unsaved={unsaved} {...handlers} />);
const writeText = vi.fn();
const value = (name: string) => screen.getByText(name, { selector: "dt" }).nextElementSibling?.textContent;

describe("LabelDetailsPanel", () => {
  beforeEach(() => {
    Object.values(handlers).forEach((handler) => handler.mockReset());
    writeText.mockReset().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  });
  afterEach(() => { Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined }); });

  it("shows every value with its unit", () => {
    mount([entry(5)]);
    expect(["Mito ID", "Volume", "Length", "Mean width", "Largest width", "Surface area", "Sphericity",
      "Tortuosity", "Branch points", "Voxel count", "Touches edge"].map(value)).toEqual(
      ["5", "0.09481 µm³", "1.607 µm", "210.5 nm", "288.3 nm", "1.25 µm²", "0.8123", "1.071", "0", "12,345", "No"]);
    expect(screen.getByText(/IDs belong to this volume only/)).toBeTruthy();
  });

  it("shows a dash, not 0, for what could not be measured", () => {
    mount([entry(5, { ...NOT_MEASURED, skipped_reason: "crop_limit" })]);
    expect(["Length", "Mean width", "Branch points"].map(value)).toEqual(["—", "—", "—"]);
    expect(screen.getByText(/Too large to measure here/)).toBeTruthy();
  });

  it("copies one row or all, with or without headers", async () => {
    mount([entry(5), entry(6)]);
    fireEvent.click(screen.getByRole("button", { name: "Copy This Mito" }));
    expect(await screen.findByText("Copied 1 row")).toBeTruthy();
    expect(writeText.mock.calls[0][0].split("\n").map((l: string) => l.split("\t")[1])).toEqual(["Mito ID", "5"]);

    const headers = screen.getByRole("checkbox", { name: "Include headers" }) as HTMLInputElement;
    expect(headers.checked).toBe(true);
    fireEvent.click(headers);
    expect(screen.queryByText("Copied 1 row")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /Copy All Mito/ }));
    expect(await screen.findByText("Copied 2 rows")).toBeTruthy();
    expect(writeText.mock.calls[1][0].split("\n").map((l: string) => l.split("\t")[1])).toEqual(["5", "6"]);
  });

  it.each([["refuses", { writeText: vi.fn().mockRejectedValue(new Error("denied")) }], ["is missing", undefined]])(
    "selects the text for manual copying when the clipboard %s", async (_name, clipboard) => {
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: clipboard });
      mount([entry(5)]);
      fireEvent.click(screen.getByRole("button", { name: "Copy This Mito" }));
      const text = await screen.findByRole("textbox", { name: "Text to copy" }) as HTMLTextAreaElement;
      expect(screen.queryByText(/^Copied/)).toBeNull();
      expect(text.value.split("\n")).toHaveLength(2);
      await waitFor(() => expect(document.activeElement).toBe(text));
      expect([text.selectionStart, text.selectionEnd]).toEqual([0, text.value.length]);
    });

  it("keeps the copy controls outside the scrolling body in every state", async () => {
    writeText.mockRejectedValue(new Error("denied"));
    const { container, rerender } = mount([entry(5, { touches_edge: true, fragmented: true }, true), entry(6)]);
    const inBar = (...controls: HTMLElement[]) => {
      const [head, bar] = container.querySelector(".label-details")!.children;
      expect(head.className).toContain("label-details-head");
      expect(bar.className).toContain("label-details-actions");
      expect(controls.map((control) => [bar.contains(control), control.closest(".label-details-body")]))
        .toEqual(controls.map(() => [true, null]));
    };
    const button = (name: string | RegExp) => screen.getByRole("button", { name }) as HTMLButtonElement;
    const controls = () => [button("Copy This Mito"), button(/^Copy All Mito/),
      screen.getByRole("checkbox", { name: "Include headers" }), container.querySelector<HTMLElement>(".label-details-copied")!];
    inBar(...controls());
    // The values do scroll, so the check above means something.
    expect(screen.getByText("Voxel count").closest(".label-details-body")).toBeTruthy();

    fireEvent.click(button("Copy This Mito"));
    const manual = (await screen.findByRole("textbox", { name: "Text to copy" })).closest(".label-details-manual")!;
    expect(manual.previousElementSibling?.className).toContain("label-details-actions");
    expect(manual.closest(".label-details-body")).toBeNull();

    for (const open of [opened(7, { loading: true }), opened(null)]) {
      rerender(<LabelDetailsPanel open={open} entries={[]} unsaved={false} {...handlers} />);
      inBar(...controls());
      expect([button("Copy This Mito").disabled, button("Copy All Mito").disabled]).toEqual([true, true]);
    }
  });

  describe("measuring several", () => {
    const run = (rest: Partial<LabelDetailsRun>): LabelDetailsRun =>
      ({ status: "running", total: 40, done: 12, skipped: 0, failed: [], waiting: false, ...rest });
    const mountRun = (state: LabelDetailsRun, entries = [entry(5), entry(6)]) => {
      const onStop = vi.fn();
      const onMeasureMany = vi.fn();
      const panel = (current: LabelDetailsRun | null, rows: LabelDetailsEntry[]) => (
        <LabelDetailsPanel open={opened(5)} entries={rows} unsaved={false} {...handlers}
          run={current} onStop={onStop} onMeasureMany={onMeasureMany} />);
      const view = render(panel(state, entries));
      return { ...view, onStop, onMeasureMany, update: (current: LabelDetailsRun | null, rows = entries) =>
        view.rerender(panel(current, rows)) };
    };

    it("shows progress and Stop outside the scrolling body, and holds the table back", () => {
      const { onStop, update } = mountRun(run({}));
      const progress = screen.getByText("12 of 40");
      const stop = screen.getByRole("button", { name: "Stop" });
      for (const element of [progress, stop]) expect(element.closest(".label-details-body")).toBeNull();
      const table = screen.getByRole("button", { name: /^Copy All Mito/ }) as HTMLButtonElement;
      expect(table.disabled).toBe(true);
      expect(table.title).toMatch(/Not finished/);
      expect((screen.getByRole("button", { name: "Copy This Mito" }) as HTMLButtonElement).disabled).toBe(false);
      fireEvent.click(stop);
      expect(onStop).toHaveBeenCalledOnce();

      update(run({ waiting: true }));
      expect(screen.getByText(/server busy, waiting/)).toBeTruthy();
      update(run({ status: "stopped" }));
      expect(screen.getByText("Stopped. 12 of 40 measured.")).toBeTruthy();
      expect(table.disabled).toBe(false);
    });

    it("lists the failed IDs by reason and tries only those again", () => {
      const { onMeasureMany } = mountRun(run({ status: "finished", total: 5, done: 5, skipped: 2, failed: [
        { id: 7, message: "Gone." }, { id: 9, message: "Broken." }, { id: 12, message: "Gone." }] }));
      expect(screen.getByText("Done. 2 of 5 measured. 2 already up to date. 3 failed.")).toBeTruthy();
      expect(screen.getByRole("alert").textContent).toBe("Not measured: mito 7, 12. Gone.Not measured: mito 9. Broken.");
      fireEvent.click(screen.getByRole("button", { name: "Try again" }));
      expect(onMeasureMany).toHaveBeenCalledWith([7, 9, 12]);
    });

    it("explains a refused run and names the Measurements page", () => {
      mountRun(run({ status: "too_many", total: 201, done: 0 }));
      expect(screen.getByRole("alert").textContent).toMatch(/201 to measure is too many: at most 200.*manager.*Measurements page.*CSV/);
    });

    it("keeps the text to copy while other rows arrive, and drops it when its row changes", async () => {
      writeText.mockRejectedValue(new Error("denied"));
      const { update } = mountRun(run({}));
      fireEvent.click(screen.getByRole("button", { name: "Copy This Mito" }));
      await screen.findByRole("textbox", { name: "Text to copy" });
      update(run({ done: 13 }), [entry(5), entry(6), entry(7)]);
      expect(screen.getByRole("textbox", { name: "Text to copy" })).toBeTruthy();
      update(run({ done: 13 }), [entry(5, {}, true), entry(6), entry(7)]);
      expect(screen.queryByRole("textbox", { name: "Text to copy" })).toBeNull();
    });
  });

  it("does not say Copied before the write finishes", async () => {
    let finish!: () => void;
    writeText.mockImplementation(() => new Promise<void>((resolve) => { finish = resolve; }));
    mount([entry(5)]);
    fireEvent.click(screen.getByRole("button", { name: "Copy This Mito" }));
    await act(async () => {});
    expect(screen.queryByText("Copied 1 row")).toBeNull();
    await act(async () => finish());
    expect(screen.getByText("Copied 1 row")).toBeTruthy();
  });

  it("marks an out-of-date row and offers Refresh", () => {
    mount([entry(5, {}, true), entry(6)]);
    expect(screen.getByText(/^Out of date: the saved labels/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    fireEvent.click(screen.getByRole("button", { name: "Refresh mito 5, out of date" }));
    expect(handlers.onShow.mock.calls).toEqual([[5], [5]]);
    expect(screen.queryByRole("button", { name: "Refresh mito 6, out of date" })).toBeNull();
  });

  it("says that unsaved edits are not included", () => {
    mount([entry(5)], opened(5), true);
    expect(screen.getByText(/Numbers are from the last save/)).toBeTruthy();
  });

  it("shows loading and errors, with a way to retry", () => {
    const { rerender } = mount([], opened(5, { loading: true }));
    expect(screen.getByText("Measuring…")).toBeTruthy();
    rerender(<LabelDetailsPanel entries={[]} unsaved {...handlers}
      open={opened(5, { error: "Label 5 is not in the saved labels.", notSaved: true })} />);
    expect(screen.getByRole("alert").textContent).toContain("Save your edits first");
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(handlers.onShow).toHaveBeenCalledWith(5);
  });

  it("removes one row, clears all, and closes by button or Escape without leaking keys", () => {
    const viewerKey = vi.fn();
    window.addEventListener("keydown", viewerKey);
    try {
      mount([entry(5), entry(6)]);
      fireEvent.click(screen.getByRole("button", { name: "Remove mito 6" }));
      expect(handlers.onRemove).toHaveBeenCalledWith(6);
      fireEvent.click(screen.getByRole("button", { name: "Clear all" }));
      expect(handlers.onClear).toHaveBeenCalledTimes(1);
      const copy = screen.getByRole("button", { name: "Copy This Mito" });
      fireEvent.keyDown(copy, { key: "b" });
      expect(handlers.onClose).not.toHaveBeenCalled();
      fireEvent.keyDown(copy, { key: "Escape" });
      fireEvent.click(screen.getByRole("button", { name: "Close details" }));
      expect(handlers.onClose).toHaveBeenCalledTimes(2);
      expect(viewerKey).not.toHaveBeenCalled();
      // A mouse click leaves the keyboard with the viewer.
      expect(fireEvent.mouseDown(copy)).toBe(false);
    } finally { window.removeEventListener("keydown", viewerKey); }
  });
});
