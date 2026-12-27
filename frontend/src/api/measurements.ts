import { api } from "./client";

export type MeasurementSource = "official" | "working";
// Rows written before corrected lengths have only the fields up to skipped_reason;
// skeleton_length_um is always the raw cable length.
export interface MitoMeasurement {
  label_id: number;
  voxel_count: number;
  volume_um3: number;
  skeleton_length_um: number | null;
  touches_edge?: boolean;
  skipped_reason?: string | null;
  length_um?: number | null;
  length_raw_um?: number | null;
  length_method?: "skeleton" | "centre_curve" | "wavefront" | null;
  short_object?: boolean | null;
  width_mean_nm?: number | null;
  width_median_nm?: number | null;
  width_min_nm?: number | null;
  width_max_nm?: number | null;
  branch_points?: number | null;
  endpoints?: number | null;
  longest_path_um?: number | null;
  longest_path_raw_um?: number | null;
  end_to_end_um?: number | null;
  tortuosity?: number | null;
  surface_area_um2?: number | null;
  sphericity?: number | null;
  /** Connected pieces; lengths, widths and surface are of the largest one. */
  n_pieces?: number | null;
  outside_largest_frac?: number | null;
  fragmented?: boolean | null;
}
/** Whether a row carries the corrected length (results measured after it was added). */
export const hasCorrectedLength = (row: MitoMeasurement) => "length_um" in row;
export interface MeasurementResult {
  rows: MitoMeasurement[];
  measured_at: string;
  source: MeasurementSource;
  voxel_size_nm_zyx: [number, number, number];
  dust_size_voxels: number;
  method: string;
  scope: string;
}
export interface MeasurementJob {
  id: number;
  source: MeasurementSource;
  status: "queued" | "submitted" | "running" | "succeeded" | "failed" | "cancelled";
  created_at: string;
  finished_at: string | null;
  error: string;
  is_current: boolean;
  result: MeasurementResult | null;
}
export const getMeasurements = (volume: number, source: MeasurementSource) =>
  api.get<{ job: MeasurementJob | null }>(`/volumes/${volume}/measurements/?source=${source}`);
export const runMeasurements = (volume: number, source: MeasurementSource) =>
  api.post<{ job: MeasurementJob }>(`/volumes/${volume}/measurements/`, { source });

// Per-label columns in the order of measurements.CSV_FIELDS (backend), which follows the
// delivery mitochondria.csv: corrected length early, morphology, raw lengths last.
export const MEASUREMENT_CSV_FIELDS = [
  "label_id", "voxel_count", "volume_um3", "length_um", "touches_edge", "skipped_reason",
  "width_mean_nm", "width_median_nm", "width_min_nm", "width_max_nm", "branch_points", "endpoints",
  "longest_path_um", "end_to_end_um", "tortuosity", "surface_area_um2", "sphericity",
  "short_object", "length_method", "n_pieces", "outside_largest_frac", "fragmented",
  "length_raw_um", "longest_path_raw_um",
] as const;

const csvCell = (value: unknown) => (value == null ? "" : String(value));

export function measurementCSV(volume: number, job: MeasurementJob): string {
  const result = job.result;
  if (!result) return "";
  const header = ["volume_id", "run_id", "source", "measured_at", "voxel_size_z_nm", "voxel_size_y_nm", "voxel_size_x_nm",
    "dust_size_voxels", ...MEASUREMENT_CSV_FIELDS].join(",");
  return [header, ...result.rows.map(row => {
    // An older result has only the raw skeleton_length_um: it is exported as length_raw_um,
    // and the corrected length and morphology columns stay empty.
    const values: Record<string, unknown> = hasCorrectedLength(row) ? { ...row } : { ...row, length_raw_um: row.skeleton_length_um };
    return [
      volume, job.id, result.source, result.measured_at, ...result.voxel_size_nm_zyx, result.dust_size_voxels,
      ...MEASUREMENT_CSV_FIELDS.map(field => csvCell(values[field])),
    ].join(",");
  })].join("\n") + "\n";
}


/** One label measured on its own, for the viewer's Details panel. */
export interface LabelMeasurement {
  /** `volume_um3` is null without a voxel size; `skipped_reason` can also be
   * `no_voxel_size` or `no_voxels`, explained in `reason`. */
  row: Omit<MitoMeasurement, "volume_um3"> & { volume_um3: number | null };
  reason: string;
  voxel_size_nm_zyx: [number, number, number] | null;
  method: string;
  volume_id: number;
  volume_name: string;
  /** Revision of the saved labels measured, as in `LabelIdsResponse.revision`. */
  revision: string;
}
export const getLabelMeasurement = (taskId: number, labelId: number, signal?: AbortSignal) =>
  api.get<LabelMeasurement>(`/tasks/${taskId}/labels/${labelId}/measurements/`, signal);

export interface MeasurementSpacing {
  voxel_size_um_zyx: [number | null, number | null, number | null];
  origins: Array<"registered" | "source_file" | "unknown">;
}
export const getMeasurementSpacing = (volume: number) =>
  api.get<MeasurementSpacing>(`/volumes/${volume}/measurement-spacing/`);
