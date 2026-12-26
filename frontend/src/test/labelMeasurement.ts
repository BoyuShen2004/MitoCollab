import type { LabelMeasurement } from "../api/measurements";

/** A Details response as the server sends it; override what a test is about. */
export function labelMeasurement(
  id: number,
  row: Partial<LabelMeasurement["row"]> = {},
  rest: Partial<Omit<LabelMeasurement, "row">> = {},
): LabelMeasurement {
  return {
    row: {
      label_id: id, voxel_count: 12345, volume_um3: 0.0948096, skeleton_length_um: 2.1, touches_edge: false,
      skipped_reason: null, length_um: 1.6071, length_raw_um: 2.1, length_method: "skeleton", short_object: false,
      width_mean_nm: 210.5, width_median_nm: 208, width_min_nm: 150, width_max_nm: 288.25, branch_points: 0,
      endpoints: 2, longest_path_um: 1.6071, longest_path_raw_um: 2.1, end_to_end_um: 1.5, tortuosity: 1.0714,
      surface_area_um2: 1.25, sphericity: 0.8123, n_pieces: 1, outside_largest_frac: 0, fragmented: false,
      ...row,
    },
    reason: "", voxel_size_nm_zyx: [30, 8, 8], method: "morphology/9", volume_id: 3, volume_name: "Cortex 1",
    revision: "r1", ...rest,
  };
}

/** What the server sends when a value is not available: null, never 0. */
export const NOT_MEASURED = {
  length_um: null, length_raw_um: null, length_method: null, short_object: null, width_mean_nm: null,
  width_median_nm: null, width_min_nm: null, width_max_nm: null, branch_points: null, endpoints: null,
  longest_path_um: null, longest_path_raw_um: null, end_to_end_um: null, tortuosity: null,
  surface_area_um2: null, sphericity: null, n_pieces: null, outside_largest_frac: null, fragmented: null,
} as const;
