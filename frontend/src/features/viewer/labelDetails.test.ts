import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import type { LabelMeasurement } from "../../api/measurements";
import { labelMeasurement, NOT_MEASURED } from "../../test/labelMeasurement";
import {
  EDGE_NOTE, LabelDetailsStore, labelDetailsTSV, MAX_RUN, measurementNotes, OUTDATED_NOTE, plainNumber, textCell,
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

  it("orders the rows by mito ID", () => {
    const text = labelDetailsTSV([12, 3, 101, 20].map((id) => entry(labelMeasurement(id))), { headers: false });
    expect(cells(text).map((row) => row[1])).toEqual(["3", "12", "20", "101"]);
  });

  it("rounds measurements to 6 significant digits but not IDs and counts", () => {
    const [row] = cells(labelDetailsTSV([entry(labelMeasurement(12345678, {
      volume_um3: 0.0865440123, length_um: 1.7102977719, width_mean_nm: 258.9031730147, width_max_nm: 1234567.8,
      surface_area_um2: 1.5e-7, sphericity: 0.66736030374, tortuosity: 1, branch_points: 0, voxel_count: 123456789,
    }))], { headers: false }));
    expect(row.slice(1, 11)).toEqual(["12345678", "0.086544", "1.7103", "258.903", "1234570", "0.00000015", "0.66736",
      "1", "0", "123456789"]);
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

describe("measuring several mitochondria", () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });
  const busy = () => new ApiError(503, "Another label is being measured right now.", null);
  function setup(answer: (id: number) => Promise<LabelMeasurement> = async (id) => labelMeasurement(id)) {
    let inFlight = 0;
    const seen = { most: 0 };
    const measure = vi.fn(async (_task: number, id: number, _signal?: AbortSignal) => {
      seen.most = Math.max(seen.most, ++inFlight);
      try { return await answer(id); } finally { inFlight -= 1; }
    });
    const store = new LabelDetailsStore();
    const view = renderHook((props: { task: number; store: LabelDetailsStore }) =>
      useLabelDetails(props.store, props.task, measure), { initialProps: { task: 4, store } });
    return { ...view, measure, store, seen, asked: () => measure.mock.calls.map((call) => call[1]) };
  }
  const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
  const ids = (entries: LabelDetailsEntry[]) => entries.map((e) => e.id);

  it("asks one at a time, with a pause, and adds every row", async () => {
    const { result, asked, seen } = setup();
    act(() => { void result.current.measureMany([9, 5, 7, 5]); });
    await pass(0);
    expect(asked()).toEqual([5]);
    expect(result.current.open).toMatchObject({ id: null });
    expect(result.current.run).toMatchObject({ status: "running", done: 1, total: 3 });
    await pass(200);
    expect(asked()).toEqual([5]);
    await pass(100);
    expect(asked()).toEqual([5, 7]);
    await pass(1000);
    expect(result.current.run).toMatchObject({ status: "finished", done: 3, total: 3, failed: [] });
    expect(ids(result.current.entries)).toEqual([5, 7, 9]);
    expect(seen.most).toBe(1);
  });

  it("skips rows that are up to date and measures out-of-date rows again", async () => {
    const { result, asked, store } = setup(async (id) => labelMeasurement(id, {}, { revision: "r2" }));
    act(() => {
      store.observeRevision("r1");
      for (const id of [5, 6]) store.add(id, labelMeasurement(id), store.begin());
      store.recordSave("r1", "r2", [6]);
    });
    act(() => { void result.current.measureMany([5, 6, 7]); });
    await pass(2000);
    expect(asked()).toEqual([6, 7]);
    expect(result.current.run).toMatchObject({ status: "finished", total: 2, skipped: 1 });
    expect(result.current.entries.some((e) => e.outdated)).toBe(false);
    act(() => { void result.current.measureMany([5, 6, 7]); });
    await pass(2000);
    expect(asked()).toEqual([6, 7]);
    expect(result.current.run).toMatchObject({ status: "finished", total: 0, skipped: 3 });
  });

  it("marks rows a save touches during the run, and only those", async () => {
    const { result, store } = setup();
    act(() => store.observeRevision("r1"));
    act(() => { void result.current.measureMany([5, 6]); });
    await pass(0);
    act(() => store.recordSave("r1", "r2", [5]));
    await pass(2000);
    expect(result.current.entries.map((e) => [e.id, e.outdated])).toEqual([[5, true], [6, false]]);
  });

  it("stops, keeps the finished rows and ignores the late response", async () => {
    let finish!: (m: LabelMeasurement) => void;
    const { result, asked, measure } = setup((id) =>
      (id === 6 ? new Promise((resolve) => { finish = resolve; }) : Promise.resolve(labelMeasurement(id))));
    act(() => { void result.current.measureMany([5, 6, 7]); });
    await pass(1000);
    act(() => result.current.stop());
    expect(measure.mock.calls[1][2]?.aborted).toBe(true);
    await act(async () => finish(labelMeasurement(6)));
    await pass(5000);
    expect(asked()).toEqual([5, 6]);
    expect(ids(result.current.entries)).toEqual([5]);
    expect(result.current.run).toMatchObject({ status: "stopped", done: 1, total: 3 });
  });

  it("waits and asks again when the server is busy", async () => {
    let refusals = 2;
    const { result, asked } = setup(async (id) => {
      if (id === 6 && refusals-- > 0) throw busy();
      return labelMeasurement(id);
    });
    act(() => { void result.current.measureMany([5, 6, 7]); });
    await pass(300);
    expect(result.current.run).toMatchObject({ waiting: true, done: 1 });
    await pass(60_000);
    expect(asked()).toEqual([5, 6, 6, 6, 7]);
    expect(result.current.run).toMatchObject({ status: "finished", done: 3, failed: [], waiting: false });
  });

  it("does not wait through every mitochondrion when the server stays unavailable", async () => {
    const { result, asked } = setup(async () => { throw busy(); });
    act(() => { void result.current.measureMany([5, 6, 7]); });
    await pass(60_000);
    expect(asked()).toEqual([5, 5, 5, 5, 5, 5, 6, 7]);
    expect(result.current.run?.failed.map((f) => f.id)).toEqual([5, 6, 7]);
  });

  it("carries on after a failure, lists it, and can try it again", async () => {
    let broken = true;
    const { result, asked } = setup(async (id) => {
      if (id === 17 && broken) throw new ApiError(500, "This label could not be measured.", null);
      return labelMeasurement(id);
    });
    const many = Array.from({ length: 40 }, (_, i) => i + 1);
    act(() => { void result.current.measureMany(many); });
    await pass(30_000);
    expect(result.current.run).toMatchObject({
      status: "finished", done: 40, failed: [{ id: 17, message: "This label could not be measured." }] });
    expect(ids(result.current.entries)).toEqual(many.filter((id) => id !== 17));
    broken = false;
    act(() => { void result.current.measureMany(result.current.run!.failed.map((f) => f.id)); });
    await pass(1000);
    expect(asked().slice(40)).toEqual([17]);
    expect(result.current.run).toMatchObject({ status: "finished", failed: [] });
    expect(result.current.entries).toHaveLength(40);
  });

  it("measures 200 but refuses 201 before asking for any", async () => {
    const { result, measure, store } = setup();
    const many = Array.from({ length: MAX_RUN + 1 }, (_, i) => i + 1);
    act(() => { void result.current.measureMany(many); });
    await pass(1000);
    expect(measure).not.toHaveBeenCalled();
    expect(result.current.run).toMatchObject({ status: "too_many", total: 201 });
    // One of them is up to date already, so 200 are left to measure.
    act(() => store.add(1, labelMeasurement(1), store.begin()));
    act(() => { void result.current.measureMany(many); });
    await pass(60_000);
    expect(measure).toHaveBeenCalledTimes(200);
    expect(result.current.run).toMatchObject({ status: "finished", total: 200, skipped: 1 });
  });

  it.each(["another task opens", "the page is left"])("stops when %s", async (what) => {
    const { result, rerender, unmount, asked, store, measure } = setup();
    act(() => { void result.current.measureMany([5, 6, 7]); });
    await pass(0);
    const other = new LabelDetailsStore();
    if (what === "the page is left") unmount();
    else rerender({ task: 5, store: other });
    await pass(5000);
    expect(asked()).toEqual([5]);
    expect(measure.mock.calls[0][2]?.aborted).toBe(true);
    expect(ids(store.getSnapshot())).toEqual([5]);
    expect(other.getSnapshot()).toEqual([]);
    if (what !== "the page is left") expect([result.current.open, result.current.run]).toEqual([null, null]);
  });

  it("goes on when the panel closes or one mitochondrion is opened, still one request at a time", async () => {
    const { result, seen, asked } = setup(async (id) => {
      await new Promise((resolve) => { setTimeout(resolve, 500); });
      return labelMeasurement(id);
    });
    act(() => { void result.current.measureMany([5, 6, 7]); });
    await pass(100);
    act(() => result.current.show(20));
    await pass(1000);
    expect(result.current.open).toMatchObject({ id: 20, loading: false });
    act(() => result.current.close());
    expect(result.current.run?.status).toBe("running");
    await pass(5000);
    expect(asked()).toEqual([5, 20, 6, 7]);
    expect(seen.most).toBe(1);
    expect(ids(result.current.entries)).toEqual([5, 6, 7, 20]);
  });
});
