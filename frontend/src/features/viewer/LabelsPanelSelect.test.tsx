import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { LabelSummaryRow } from "../../api/viewer";
import LabelsPanel, { type LabelsScope } from "./LabelsPanel";

/** Ticking labels for "Measure selected". */

const rowsOf = (count: number): LabelSummaryRow[] => Array.from({ length: count }, (_, i) => ({
  id: i + 1, voxel_count: (i + 1) * 10, z_start: 0, z_end: 1, state: i % 2 ? "verified" : "edited",
  origin: "manual", verified_at: "",
}));
const spies = { select: vi.fn(), details: vi.fn(), measure: vi.fn(), hide: vi.fn() };

function Harness({ rows, slice = [], scope: first = "all", withDetails = true, measuring = null, readOnly = false }: {
  rows: LabelSummaryRow[]; slice?: number[]; scope?: LabelsScope; withDetails?: boolean;
  measuring?: { done: number; total: number } | null; readOnly?: boolean;
}) {
  const [scope, setScope] = useState<LabelsScope>(first);
  const [selected, setSelected] = useState<ReadonlySet<number>>(new Set());
  return (
    <LabelsPanel scope={scope} onScopeChange={setScope} activeId={1} onSelectLabel={spies.select}
      sliceInstances={slice} rows={rows} rowsLoading={false} hiddenIds={new Set()} soloId={null}
      onToggleHidden={spies.hide} onToggleSolo={vi.fn()} onResetVisibility={vi.fn()} pinnedIds={new Set()}
      onTogglePinned={vi.fn()} onPinMany={vi.fn()} onClearPins={vi.fn()} hideVerified={false}
      onHideVerifiedChange={vi.fn()} onLifecycleAction={vi.fn()} onRefresh={vi.fn()} readOnly={readOnly}
      onDetails={withDetails ? spies.details : undefined} selectedIds={selected}
      onSelectedIdsChange={setSelected} onMeasureSelected={spies.measure} measuring={measuring} />
  );
}
const box = (id: number) => screen.getByRole("checkbox", { name: `Select label ${id}` }) as HTMLInputElement;
const press = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const measured = () => {
  press(/^Measure selected/);
  return spies.measure.mock.calls[spies.measure.mock.calls.length - 1][0] as number[];
};

describe("selecting labels to measure", () => {
  beforeEach(() => {
    Object.values(spies).forEach((spy) => spy.mockReset());
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  });

  it.each(["slice", "all"] as const)("ticks a row under %s without selecting the label", (scope) => {
    render(<Harness rows={rowsOf(3)} slice={[1, 2, 3]} scope={scope} />);
    // The mouse press leaves the keyboard with the canvas.
    expect(fireEvent.mouseDown(box(2))).toBe(false);
    fireEvent.click(box(2));
    expect(box(2).checked).toBe(true);
    expect(measured()).toEqual([2]);
    fireEvent.click(box(2));
    expect(screen.getByRole("button", { name: "Measure selected (0)" })).toHaveProperty("disabled", true);
    fireEvent.click(screen.getByRole("button", { name: "Show details of label 3" }));
    expect(spies.details).toHaveBeenCalledWith(3);
    expect(spies.select).not.toHaveBeenCalled();
  });

  it("ticks a range with Shift-click, in the order shown", () => {
    render(<Harness rows={rowsOf(9)} />);
    fireEvent.click(box(3));
    fireEvent.click(box(6), { shiftKey: true });
    expect(measured()).toEqual([3, 4, 5, 6]);
    fireEvent.click(box(1), { shiftKey: true });
    expect(measured().sort()).toEqual([1, 2, 3, 4, 5, 6]);
    press("Clear selection");
    press(/Filters Options/);
    press("↓ Size");
    fireEvent.click(box(9));
    fireEvent.click(box(7), { shiftKey: true });
    expect(measured()).toEqual([9, 8, 7]);
  });

  it("selects all shown with the search and the state filter, and keeps what was ticked", () => {
    render(<Harness rows={rowsOf(30)} />);
    fireEvent.click(box(5));
    fireEvent.change(screen.getByPlaceholderText(/Search label ID/), { target: { value: "2" } });
    press(/Filters Options/);
    fireEvent.change(screen.getByRole("combobox"), { target: { value: "verified" } });
    press("Select all shown");
    expect(measured()).toEqual([5, 2, 12, 20, 22, 24, 26, 28]);
    expect(screen.getByText("1 selected not shown")).toBeTruthy();
    press("Clear selection");
    expect(screen.getByRole("button", { name: "Measure selected (0)" })).toBeTruthy();
  });

  it("selects only this layer's labels on that tab", () => {
    render(<Harness rows={rowsOf(30)} slice={[4, 8]} scope="slice" />);
    press("Select all shown");
    expect(measured()).toEqual([4, 8]);
  });

  it("selects every row of a long list, not only the rendered ones", () => {
    const { container } = render(<Harness rows={rowsOf(1500)} />);
    expect(container.querySelectorAll("li[data-row]").length).toBeLessThan(100);
    press("Select all shown");
    expect(measured()).toHaveLength(1500);
  });

  it("shows a run's progress in place of the button", () => {
    render(<Harness rows={rowsOf(3)} measuring={{ done: 12, total: 40 }} />);
    press("Measuring: 12 of 40");
    expect(spies.measure).toHaveBeenCalledOnce();
  });

  it("works in View mode, and offers nothing where Details is hidden", () => {
    const { unmount } = render(<Harness rows={rowsOf(3)} readOnly />);
    expect(box(1)).toBeTruthy();
    unmount();
    for (const scope of ["slice", "all"] as const) {
      const view = render(<Harness rows={rowsOf(3)} slice={[1, 2, 3]} scope={scope} withDetails={false} readOnly />);
      expect(screen.queryByRole("checkbox", { name: /^Select label/ })).toBeNull();
      expect(screen.queryByRole("button", { name: /[Dd]etails|Select all shown|Clear selection|Measure/ })).toBeNull();
      expect(view.container.querySelector(".labels-list-details, .labels-select-bar")).toBeNull();
      view.unmount();
    }
  });
});
