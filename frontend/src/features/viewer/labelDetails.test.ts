import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import type { LabelMeasurement } from "../../api/measurements";
import { labelMeasurement, NOT_MEASURED } from "../../test/labelMeasurement";
import {
  EDGE_NOTE, LabelDetailsStore, labelDetailsTSV, measurementNotes, OUTDATED_NOTE, plainNumber, textCell,
  UNSAVED_NOTE, useLabelDetails, type LabelDetailsEntry,
} from "./labelDetails";

const HEADERS = [
  "Volume name", "Mito ID", "Volume (um3)", "Length (um)", "Mean width (nm)", "Largest width (nm)",
  "Surface area (um2)", "Sphericity", "Tortuosity", "Branch points", "Voxel count", "Touches edge", "Note",
];
const entry = (measurement: LabelMeasurement, outdated = false): LabelDetailsEntry => ({
  id: measurement.row.label_id, measurement, measuredAt: new Date(0), outdated,
});
const cells = (text: string) => text.split("\n").map((line) => line.split("\t"));

describe("copied table", () => {
  it("puts one value in each cell, with units in the headers", () => {
    const rows = cells(labelDetailsTSV([entry(labelMeasurement(7)), entry(labelMeasurement(9, { touches_edge: true }))],
      { headers: true }));
    expect(rows).toEqual([
      HEADERS,
      ["Cortex 1", "7", "0.0948096", "1.6071", "210.5", "288.25", "1.25", "0.8123", "1.0714", "0", "12345", "no", ""],
      ["Cortex 1", "9", "0.0948096", "1.6071", "210.5", "288.25", "1.25", "0.8123", "1.0714", "0", "12345", "yes", EDGE_NOTE],
    ]);
  });

  it("leaves the headers out on request", () => {
    const rows = cells(labelDetailsTSV([entry(labelMeasurement(7))], { headers: false }));
    expect(rows).toHaveLength(1);
    expect(rows[0]).toHaveLength(HEADERS.length);
    expect(rows[0][1]).toBe("7");
  });

  it("copies missing values as empty cells, never 0", () => {
    const [row] = cells(labelDetailsTSV([entry(labelMeasurement(7,
      { ...NOT_MEASURED, volume_um3: null, touches_edge: undefined, skipped_reason: "no_voxel_size" },
      { reason: "No voxel size." }))], { headers: false }));
    expect(row).toEqual(["Cortex 1", "7", "", "", "", "", "", "", "", "", "12345", "", "No voxel size."]);
  });

  it("writes plain decimals without exponents or separators", () => {
    expect(plainNumber(1.5e-7)).toBe("0.00000015");
    expect(plainNumber(1234567.25)).toBe("1234567.25");
    expect(plainNumber(0)).toBe("0");
    expect([plainNumber(null), plainNumber(undefined), plainNumber(NaN)]).toEqual(["", "", ""]);
  });

  it.each(["=1+1", "+A1", "-2", "@SUM(A1)", " \t=1+1"])("keeps the volume name %j as text", (name) => {
    expect(textCell(name)).toBe(`'${name.trim()}`);
  });

  it("keeps tabs, line breaks and quotes in a name inside one cell", () => {
    const name = 'a\tb\r\nc\u2028d "e"';
    const rows = cells(labelDetailsTSV([entry(labelMeasurement(7, {}, { volume_name: name }))], { headers: true }));
    expect(rows.map((row) => row.length)).toEqual([13, 13]);
    expect(rows[1][0]).toBe('a b c d "e"');
    expect(textCell('"open')).toBe('"""open"');
  });

  it("says in the note when a row is out of date or edits are unsaved", () => {
    const [row] = cells(labelDetailsTSV([entry(labelMeasurement(7), true)], { headers: false, unsaved: true }));
    expect(row[12]).toBe(`${OUTDATED_NOTE} ${UNSAVED_NOTE}`);
  });
});

describe("remarks in plain words", () => {
  const notes = (row: Partial<LabelMeasurement["row"]>, reason = "") =>
    measurementNotes(labelMeasurement(7, row, { reason })).join(" ");

  it("covers edge, too large, too small, fragmented and server reasons", () => {
    expect(notes({})).toBe("");
    expect(notes({ touches_edge: true })).toBe(
      "Reaches the edge of this volume, so it is probably cut off. Volume and length cover only the visible part.");
    expect(notes({ ...NOT_MEASURED, skipped_reason: "crop_limit" })).toContain("Too large");
    expect(notes({ ...NOT_MEASURED })).toContain("Too small to have a length");
    expect(notes({ fragmented: true, outside_largest_frac: 0.31 })).toMatch(/two mitochondria under one ID.*31%/);
    expect(notes({ ...NOT_MEASURED, skipped_reason: "no_voxels" }, "This label has no voxels.")).toBe("This label has no voxels.");
  });
});

describe("which rows are out of date", () => {
  const outdated = (store: LabelDetailsStore) => store.getSnapshot().filter((e) => e.outdated).map((e) => e.id);
  const filled = () => {
    const store = new LabelDetailsStore();
    store.observeRevision("r1");
    store.add(5, labelMeasurement(5), store.begin());
    store.add(6, labelMeasurement(6), store.begin());
    return store;
  };

  it("marks only the labels a save changed", () => {
    const store = filled();
    store.recordSave("r1", "r2", [5]);
    expect(outdated(store)).toEqual([5]);
    store.recordSave("r2", "r3", [8]);
    expect(outdated(store)).toEqual([5]);
    store.add(5, labelMeasurement(5, {}, { revision: "r3" }), store.begin());
    expect(outdated(store)).toEqual([]);
    expect(store.getSnapshot().map((e) => e.id)).toEqual([5, 6]);
  });

  it("marks every row when it is unknown what changed", () => {
    for (const change of [
      (s: LabelDetailsStore) => s.recordSave("r1", "r2", undefined),
      (s: LabelDetailsStore) => s.observeRevision("someone-else"),
      (s: LabelDetailsStore) => s.invalidate(),
    ]) {
      const store = filled();
      change(store);
      expect(outdated(store)).toEqual([5, 6]);
    }
  });

  it("does not show a response measured before a save as current", () => {
    const store = filled();
    const started = store.begin();
    store.recordSave("r1", "r2", [5]);
    store.add(5, labelMeasurement(5), started);
    expect(outdated(store)).toEqual([5]);
    // ...but a label that save did not touch is still current.
    store.add(6, labelMeasurement(6), started);
    expect(outdated(store)).toEqual([5]);
  });

  it("takes a newer revision from a measurement and marks the older rows", () => {
    const store = filled();
    store.add(6, labelMeasurement(6, {}, { revision: "r2" }), store.begin());
    expect(outdated(store)).toEqual([5]);
  });

  it("marks rows measured with another voxel size", () => {
    const store = filled();
    store.add(6, labelMeasurement(6, {}, { voxel_size_nm_zyx: [40, 8, 8] }), store.begin());
    expect(outdated(store)).toEqual([5]);
  });

  it("notices a changed or vanished label in a new summary", () => {
    const store = filled();
    store.observeCounts([{ id: 5, voxel_count: 12345 }, { id: 6, voxel_count: 12345 }]);
    store.observeCounts([]);
    expect(outdated(store)).toEqual([]);
    store.observeCounts([{ id: 5, voxel_count: 99 }]);
    expect(outdated(store)).toEqual([5, 6]);
  });
});

describe("opening mitochondria", () => {
  function setup() {
    const pending = new Map<number, { resolve: (m: LabelMeasurement) => void; reject: (e: unknown) => void }>();
    const measure = vi.fn((_task: number, id: number, _signal?: AbortSignal) =>
      new Promise<LabelMeasurement>((resolve, reject) => pending.set(id, { resolve, reject })));
    const store = new LabelDetailsStore();
    const { result } = renderHook(() => useLabelDetails(store, 4, measure));
    return { result, pending, measure, store };
  }

  it("ignores a late response after another label was opened", async () => {
    const { result, pending, measure } = setup();
    act(() => result.current.show(5));
    act(() => result.current.show(6));
    expect(measure.mock.calls[0][2]?.aborted).toBe(true);
    await act(async () => pending.get(6)!.resolve(labelMeasurement(6)));
    await act(async () => pending.get(5)!.resolve(labelMeasurement(5)));
    expect(result.current.open).toMatchObject({ id: 6, loading: false, error: null });
    expect(result.current.entries.map((e) => e.id)).toEqual([6]);
  });

  it("ignores a late error, and a response after closing", async () => {
    const { result, pending } = setup();
    act(() => result.current.show(5));
    act(() => result.current.show(6));
    await act(async () => pending.get(5)!.reject(new Error("late")));
    expect(result.current.open).toMatchObject({ id: 6, loading: true, error: null });
    act(() => result.current.close());
    await act(async () => pending.get(6)!.resolve(labelMeasurement(6)));
    expect(result.current.open).toBeNull();
    expect(result.current.entries).toEqual([]);
  });

  it("keeps one row per ID, and removes one or all", async () => {
    const { result, pending } = setup();
    for (const id of [5, 6, 5]) {
      act(() => result.current.show(id));
      await act(async () => pending.get(id)!.resolve(labelMeasurement(id)));
    }
    expect(result.current.entries.map((e) => e.id)).toEqual([5, 6]);
    act(() => result.current.remove(5));
    expect(result.current.entries.map((e) => e.id)).toEqual([6]);
    expect(result.current.open?.id).toBeNull();
    act(() => result.current.clear());
    expect(result.current.entries).toEqual([]);
  });

  it("marks an earlier row out of date when its label is gone", async () => {
    const { result, pending } = setup();
    act(() => result.current.show(5));
    await act(async () => pending.get(5)!.resolve(labelMeasurement(5)));
    act(() => result.current.show(5));
    await act(async () => pending.get(5)!.reject(new ApiError(404, "Label 5 is not in the saved labels.", null)));
    expect(result.current.open).toMatchObject({ error: "Label 5 is not in the saved labels.", notSaved: true });
    expect(result.current.entries[0].outdated).toBe(true);
  });
});
