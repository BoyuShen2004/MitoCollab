import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ApiError } from "../../api/client";
import type { LabelMeasurement } from "../../api/measurements";

/** One mitochondrion in the Details list. `outdated`: the saved label (or the
 * voxel size) changed, or may have changed, since it was measured. */
export interface LabelDetailsEntry {
  id: number;
  measurement: LabelMeasurement;
  measuredAt: Date;
  outdated: boolean;
}

interface StoredEntry {
  measurement: LabelMeasurement;
  measuredAt: Date;
  /** Newest working-label revision this row is known to describe. */
  revision: string;
  /** Out of date for a reason the revision alone does not show. */
  outdated: boolean;
}

/**
 * The mitochondria measured for one task, one row per ID, until the browser
 * page closes.
 *
 * A row is current only while its revision is the newest one this tab knows.
 * The tab learns revisions from every label plane it loads and every Save. A
 * Save also says which labels it changed, so the other rows move on to the new
 * revision instead of going out of date. Anything unexplained (someone else's
 * save, a save whose outcome is unknown) leaves every row out of date.
 */
export class LabelDetailsStore {
  private entries = new Map<number, StoredEntry>();
  private current = "";
  private epoch = 0;
  /** This tab's saves: revision before -> after, and the labels changed. */
  private saves = new Map<string, { after: string; changed: ReadonlySet<number> }>();
  private savedCounts: Map<number, number> | null = null;
  private listeners = new Set<() => void>();
  private snapshot: LabelDetailsEntry[] = [];

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  getSnapshot = () => this.snapshot;

  private publish() {
    this.snapshot = [...this.entries].map(([id, entry]) => ({
      id, measurement: entry.measurement, measuredAt: entry.measuredAt,
      outdated: entry.outdated || (this.current !== "" && entry.revision !== this.current),
    })).sort((a, b) => a.id - b.id);
    this.listeners.forEach((listener) => listener());
  }

  private moveTo(revision: string) {
    if (revision === this.current) return;
    this.current = revision;
    this.epoch += 1;
  }

  /** Follow this tab's own saves that did not touch label `id`. */
  private rollForward(id: number, revision: string): string {
    const seen = new Set<string>();
    for (let save = this.saves.get(revision); save && !save.changed.has(id) && !seen.has(revision);
      save = this.saves.get(revision)) {
      seen.add(revision);
      revision = save.after;
    }
    return revision;
  }

  /** Call when a measurement request starts; pass the result to `add`. */
  begin() {
    return this.epoch;
  }

  add(id: number, measurement: LabelMeasurement, startedAt: number) {
    const revision = this.rollForward(id, measurement.revision);
    // Nothing was learned while the request ran, so its revision is the newest.
    if (startedAt === this.epoch) this.moveTo(revision);
    const spacing = String(measurement.voxel_size_nm_zyx);
    for (const entry of this.entries.values()) {
      if (String(entry.measurement.voxel_size_nm_zyx) !== spacing) entry.outdated = true;
    }
    this.entries.set(id, { measurement, measuredAt: new Date(), revision, outdated: false });
    this.publish();
  }

  /** A label plane loaded from the server carried this revision. */
  observeRevision(revision: string | undefined) {
    if (!revision || revision === this.current) return;
    this.moveTo(revision);
    this.publish();
  }

  /** This tab saved. `changed` is null when the server did not say which labels changed. */
  recordSave(before: string, after: string | undefined, changed: readonly number[] | null | undefined) {
    if (!after || after === before) return;
    if (before && changed) this.saves.set(before, { after, changed: new Set(changed) });
    for (const [id, entry] of this.entries) entry.revision = this.rollForward(id, entry.revision);
    this.moveTo(after);
    this.publish();
  }

  /** Saved labels may have changed in a way nobody could tell us. */
  invalidate() {
    this.moveTo(`unknown:${this.epoch}`);
    this.publish();
  }

  /** A new Labels summary: catches changes made elsewhere while no plane was loaded. */
  observeCounts(rows: readonly { id: number; voxel_count: number }[]) {
    if (rows.length === 0) return; // not loaded yet
    const counts = new Map(rows.map((row) => [row.id, row.voxel_count]));
    const before = this.savedCounts;
    this.savedCounts = counts;
    if (!before) return;
    let marked = false;
    for (const [id, entry] of this.entries) {
      const count = counts.get(id) ?? 0;
      if (count !== (before.get(id) ?? 0) && count !== entry.measurement.row.voxel_count && !entry.outdated) {
        entry.outdated = marked = true;
      }
    }
    if (marked) this.publish();
  }

  markOutdated(id: number) {
    const entry = this.entries.get(id);
    if (!entry) return;
    entry.outdated = true;
    this.publish();
  }

  remove(id: number) {
    if (this.entries.delete(id)) this.publish();
  }

  clear() {
    this.entries.clear();
    this.publish();
  }
}

/** Kept outside React so switching between View and Annotate keeps the list. */
const stores = new Map<string, LabelDetailsStore>();

export function labelDetailsStore(key: string): LabelDetailsStore {
  let store = stores.get(key);
  if (!store) stores.set(key, store = new LabelDetailsStore());
  return store;
}

export interface OpenLabelDetails {
  /** The mitochondrion shown; null after its row was removed. */
  id: number | null;
  loading: boolean;
  error: string | null;
  /** The label is not in the saved file (never saved, or deleted). */
  notSaved: boolean;
}

/** At most this many mitochondria in one run; the Measurements page does whole volumes. */
export const MAX_RUN = 200;
/** Between two requests of a run, so that others get their turn at the server. */
const PAUSE_MS = 250;
/** Waits before asking a busy server again. It already waits a few seconds itself. */
const RETRY_MS = [1000, 2000, 4000, 8000, 15000];

export interface LabelDetailsRun {
  /** `too_many`: refused before starting; `total` is what it would have measured. */
  status: "running" | "finished" | "stopped" | "too_many";
  /** Mitochondria this run measures, and those finished or failed so far. */
  total: number;
  done: number;
  /** Selected, but already measured and up to date. */
  skipped: number;
  failed: { id: number; message: string }[];
  /** The server is busy; the run waits before asking again. */
  waiting: boolean;
}

const errorStatus = (error: unknown) => (error instanceof ApiError ? error.status : 0);
const errorMessage = (error: unknown) =>
  (error instanceof Error && error.message ? error.message : "Could not measure this mitochondrion.");
const nothingOpen: OpenLabelDetails = { id: null, loading: false, error: null, notSaved: false };

function pause(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener("abort", () => { clearTimeout(timer); resolve(); }, { once: true });
  });
}

export function useLabelDetails(
  store: LabelDetailsStore,
  taskId: number,
  measure: ((taskId: number, labelId: number, signal?: AbortSignal) => Promise<LabelMeasurement>) | undefined,
) {
  const entries = useSyncExternalStore(store.subscribe, store.getSnapshot);
  const [open, setOpen] = useState<OpenLabelDetails | null>(null);
  const [run, setRun] = useState<LabelDetailsRun | null>(null);
  const requestRef = useRef<AbortController | null>(null);
  const runRef = useRef<AbortController | null>(null);
  // This page asks for one measurement at a time: opening a mitochondrion waits
  // for the run's current request, and the run then waits for that one.
  const runRequestRef = useRef<Promise<void> | null>(null);
  const openRequestRef = useRef<Promise<void> | null>(null);

  const cancel = useCallback(() => {
    requestRef.current?.abort();
    requestRef.current = null;
    openRequestRef.current = null;
  }, []);

  const stop = useCallback(() => {
    if (!runRef.current) return;
    runRef.current.abort();
    runRef.current = null;
    runRequestRef.current = null;
    setRun((current) => current && { ...current, status: "stopped", waiting: false });
  }, []);

  /** Closes the panel only: a run goes on, and the Labels list still shows it. */
  const close = useCallback(() => {
    cancel();
    setOpen(null);
    if (!runRef.current) setRun(null);
  }, [cancel]);

  const show = useCallback((id: number) => {
    if (!measure) return;
    cancel();
    const request = new AbortController();
    requestRef.current = request;
    setOpen({ id, loading: true, error: null, notSaved: false });
    // An earlier run's summary has been read by now, unless it lists failures.
    setRun((current) => (current && current.status !== "running" && !current.failed.length ? null : current));
    let startedAt = 0;
    const ask = () => {
      startedAt = store.begin();
      return measure(taskId, id, request.signal);
    };
    const answer = runRequestRef.current
      ? runRequestRef.current.then(() => (request.signal.aborted ? Promise.reject(new Error("closed")) : ask()))
      : ask();
    const settled = answer.then(() => {}, () => {}).then(() => {
      if (openRequestRef.current === settled) openRequestRef.current = null;
    });
    openRequestRef.current = settled;
    answer.then((measurement) => {
      // Another label was opened, or the panel closed, in the meantime.
      if (requestRef.current !== request) return;
      store.add(id, measurement, startedAt);
      setOpen({ id, loading: false, error: null, notSaved: false });
    }, (error: unknown) => {
      if (requestRef.current !== request) return;
      const status = errorStatus(error);
      // Gone, or changed while it was measured: an earlier row is not current.
      if (status === 404 || status === 409) store.markOutdated(id);
      setOpen({ id, loading: false, notSaved: status === 404, error: errorMessage(error) });
    });
  }, [cancel, measure, store, taskId]);

  /** Measure many, one after another, skipping rows that are up to date.
   * While a run is going this only opens the panel that shows it. */
  const measureMany = useCallback(async (ids: Iterable<number>) => {
    if (!measure) return;
    setOpen((current) => current ?? nothingOpen);
    if (runRef.current) return;
    const upToDate = (id: number) => store.getSnapshot().some((entry) => entry.id === id && !entry.outdated);
    const wanted = [...new Set(ids)].sort((a, b) => a - b);
    const todo = wanted.filter((id) => !upToDate(id));
    const start = { total: todo.length, done: 0, skipped: wanted.length - todo.length, failed: [], waiting: false };
    if (todo.length > MAX_RUN) {
      setRun({ ...start, status: "too_many" });
      return;
    }
    const controller = new AbortController();
    const { signal } = controller;
    runRef.current = controller;
    setRun({ ...start, status: "running" });
    const update = (change: Partial<LabelDetailsRun>) => {
      if (runRef.current === controller) setRun((current) => current && { ...current, ...change });
    };
    const failed: LabelDetailsRun["failed"] = [];
    // Once waiting did not help, the rest is asked only once each until one works.
    let patient = true;

    const measureOne = async (id: number) => {
      for (let attempt = 0; ; attempt += 1) {
        while (openRequestRef.current) await openRequestRef.current;
        if (signal.aborted || upToDate(id)) return; // it may have been opened meanwhile
        const startedAt = store.begin();
        const request = measure(taskId, id, signal);
        const settled = request.then(() => {}, () => {});
        runRequestRef.current = settled;
        try {
          const measurement = await request;
          if (signal.aborted) return;
          store.add(id, measurement, startedAt);
          patient = true;
          return;
        } catch (error) {
          if (signal.aborted) return;
          const status = errorStatus(error);
          // Busy, or a save landed while measuring: both pass.
          if ((status === 503 || status === 409) && patient && attempt < RETRY_MS.length) {
            runRequestRef.current = null;
            update({ waiting: status === 503 });
            await pause(RETRY_MS[attempt], signal);
            continue;
          }
          if (status === 503) patient = false;
          if (status === 404 || status === 409) store.markOutdated(id);
          failed.push({ id, message: errorMessage(error) });
          return;
        } finally {
          if (runRequestRef.current === settled) runRequestRef.current = null;
        }
      }
    };

    for (const [index, id] of todo.entries()) {
      if (index > 0) await pause(PAUSE_MS, signal);
      if (!signal.aborted) await measureOne(id);
      if (signal.aborted) return;
      update({ done: index + 1, failed: [...failed], waiting: false });
    }
    update({ status: "finished" });
    runRef.current = null;
  }, [measure, store, taskId]);

  const remove = useCallback((id: number) => {
    store.remove(id);
    setOpen((current) => {
      if (current?.id !== id) return current;
      cancel();
      return nothingOpen;
    });
  }, [cancel, store]);

  const clear = useCallback(() => {
    cancel();
    stop();
    setRun(null);
    store.clear();
    setOpen((current) => current && nothingOpen);
  }, [cancel, stop, store]);

  // A different task (or leaving the page) drops the open panel, its request and the run.
  useEffect(() => () => {
    stop();
    close();
  }, [close, stop, store]);

  return { entries, open, run, show, close, measureMany, stop, remove, clear };
}

// --- What the numbers mean -------------------------------------------------

export const EDGE_NOTE =
  "Reaches the edge of this volume, so it is probably cut off. Volume and length cover only the visible part.";
export const OUTDATED_NOTE =
  "Out of date: the saved labels or the voxel size changed after this was measured.";
export const UNSAVED_NOTE = "Numbers are from the last save. Unsaved edits are not included.";

/** Plain-word remarks about one measurement, for the panel and the note column. */
export function measurementNotes({ row, reason }: LabelMeasurement): string[] {
  const notes: string[] = [];
  if (row.touches_edge) notes.push(EDGE_NOTE);
  if (row.skipped_reason === "crop_limit") {
    notes.push("Too large to measure here. Only its volume and voxel count are available.");
  } else if (row.skipped_reason) {
    notes.push(reason || "Not measured.");
  } else if (row.length_um == null) {
    notes.push("Too small to have a length or widths. Its volume is still measured.");
  }
  if (row.fragmented) {
    const share = row.outside_largest_frac;
    notes.push("In separate pieces, so it may be two mitochondria under one ID. "
      + "Length, widths, surface area and shape describe only the largest piece"
      + (share == null ? "." : `; ${Math.round(share * 100)}% of the voxels are outside it.`));
  }
  return notes;
}

// --- Copying ---------------------------------------------------------------

/** Every digit with a decimal point: never "1e-7", never "1,000". For IDs and counts. */
export function plainNumber(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "";
  const text = String(value);
  return text.includes("e") ? value.toFixed(20).replace(/\.?0+$/, "") : text;
}

/** A measured value, to 6 significant digits. */
const measuredNumber = (value: number | null | undefined) =>
  plainNumber(value == null ? value : Number(value.toPrecision(6)));

/** Text as exactly one spreadsheet cell that is never run as a formula. */
export function textCell(value: string): string {
  // eslint-disable-next-line no-control-regex
  const flat = value.replace(/[\u0000-\u001f\u007f\u0085\u2028\u2029]+/g, " ").trim();
  if (/^[=+\-@]/.test(flat)) return `'${flat}`;
  // A cell that opens with a quote is read as quoted and could swallow the next ones.
  return flat.startsWith('"') ? `"${flat.replace(/"/g, '""')}"` : flat;
}

type Column = [header: string, cell: (entry: LabelDetailsEntry, unsaved: boolean) => string];
const COLUMNS: Column[] = [
  ["Volume name", ({ measurement }) => textCell(measurement.volume_name)],
  ["Mito ID", ({ id }) => plainNumber(id)],
  ["Volume (um3)", ({ measurement }) => measuredNumber(measurement.row.volume_um3)],
  ["Length (um)", ({ measurement }) => measuredNumber(measurement.row.length_um)],
  ["Mean width (nm)", ({ measurement }) => measuredNumber(measurement.row.width_mean_nm)],
  ["Largest width (nm)", ({ measurement }) => measuredNumber(measurement.row.width_max_nm)],
  ["Surface area (um2)", ({ measurement }) => measuredNumber(measurement.row.surface_area_um2)],
  ["Sphericity", ({ measurement }) => measuredNumber(measurement.row.sphericity)],
  ["Tortuosity", ({ measurement }) => measuredNumber(measurement.row.tortuosity)],
  ["Branch points", ({ measurement }) => plainNumber(measurement.row.branch_points)],
  ["Voxel count", ({ measurement }) => plainNumber(measurement.row.voxel_count)],
  ["Touches edge", ({ measurement: { row } }) => (row.touches_edge == null ? "" : row.touches_edge ? "yes" : "no")],
  ["Note", ({ measurement, outdated }, unsaved) => textCell([
    ...(outdated ? [OUTDATED_NOTE] : []), ...(unsaved ? [UNSAVED_NOTE] : []), ...measurementNotes(measurement),
  ].join(" "))],
];

/** Tab-separated rows, by mito ID, for Excel or Google Sheets. `unsaved`: the volume has unsaved edits. */
export function labelDetailsTSV(
  entries: readonly LabelDetailsEntry[],
  { headers, unsaved = false }: { headers: boolean; unsaved?: boolean },
): string {
  const lines = [...entries].sort((a, b) => a.id - b.id).map((entry) => COLUMNS.map(([, cell]) => cell(entry, unsaved)));
  if (headers) lines.unshift(COLUMNS.map(([header]) => header));
  return lines.map((line) => line.join("\t")).join("\n");
}
