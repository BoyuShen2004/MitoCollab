# Mitochondria measurements — implementation reference

For a first run, read the [user guide](../user-guide/09-measurements.md).
For the request-to-runner code path, read the [feature walkthrough](feature-walkthrough.md).

Open **Project → Extensions → Measurements**, select a volume, and physical spacing is read automatically: registered values take priority,
then missing axes are read from the raw image header. TIFF/OME/ImageJ, NIfTI
with declared spatial units, and HDF5 `element_size_um` are supported by the
existing application readers. Unitless pixel ratios are not physical spacing.
If metadata is unavailable or incomplete, enter the actual missing Z/Y/X values
in nm. Detection does not write metadata, and complete detected spacing can be
used immediately. **Save voxel size** explicitly updates only that
volume's metadata; it does not run measurements or modify labels. Unsaved
spacing blocks measurement until saved. Volume detail pages link here.

**Mitochondria measurements** offers two explicit
sources: **Official label** (the current official reference, initially registered
labels) and **Saved working draft**.
Managers can queue a run. Users who already have access to the volume can read
its latest result for each source and export CSV. Public shares do not expose
measurement endpoints. Merely opening the page does not start computation. Setup and result lifetimes
are described in [frontend refresh and draft ownership](architecture.md#frontend-refresh-and-draft-ownership).
Saving spacing preserves the source selection and refetches the backend's
result freshness; it does not automatically rerun measurements.

Each nonzero label ID produces a voxel count, volume in µm³, a corrected length
and the raw TEASAR cable length in µm, morphology features, and an edge flag. The
volume/header storage contract is µm; the UI and skeleton engine use nm.
The measurement boundary converts µm to nm exactly once. Voxel spacing comes from
registered values or supported source-file
metadata in **Z, Y, X** order; missing, nonpositive or nonfinite spacing blocks
a run. The method excludes connected components smaller than 100 voxels from the
skeleton, but counts them in volume. Volume counts every piece of a label; lengths, widths and surface are of its
largest connected piece.

## Length: corrected and raw

`annotation/measurements.py` measures each label's padded crop with
`morphology.measure_morphology`, called exactly as `volume_measure.measure_label`
calls it (`cut_boxes=outer_face_layers(...)` for the volume faces the label
touches). The website, `measure_mito`, `measure_volume` and the stitching
deliveries therefore report the same numbers for the same mask and spacing, and
share one definition, documented under "Morphology" in [stitching](stitching.md).

- **`length_um`** is the corrected length (`Morphology.length_smoothed_nm`). The
  raw skeleton follows voxel centres, so it zigzags between equally central rows
  and climbs oblique stretches in voxel steps; and it stops beside a rounded tip
  rather than at it. The corrected length smooths each branch along its path,
  carries each end to the object's tip along its local axis (not at the volume
  edge, where the object is cut off), and measures short unbranched objects
  along their centre curve. Since `morphology/9` the line also stays inside the
  object, does not turn back on itself, and goes once round a closed ring.
- **`length_raw_um`** is the raw cable length: the sum of the skeleton's edge
  lengths, unchanged. It is kept for comparison with earlier results. On the
  lab's (30, 8, 8) nm data it reads about a third (around 34 %) longer than
  `length_um`; on the synthetic test tubes the gap is a few percent (see
  `test_measurements`).
- **`skeleton_length_um`** is the same raw value under the name results have
  always used, so existing readers keep working. It is 0 for an object without a
  skeleton, as before; every new field is `null` there instead.
- **One piece.** Since `morphology/9`, lengths (raw ones and `skeleton_length_um`
  too), widths, counts, surface area and sphericity are of the label's largest
  connected piece. `voxel_count`, `volume_um3` and `touches_edge` are of the whole
  label and did not change. `n_pieces` counts the pieces, `outside_largest_frac` is
  the share of voxels outside the largest, and `fragmented` is true from 5 %: look
  at such a label before using its length. Rows are stored as JSON, so there is no
  migration; results that say `morphology/8` or lower are not rewritten, lack these
  fields and need a new run.
- **`length_method`** is `skeleton`, `centre_curve` or `wavefront` (how `length_um`
  was measured) and **`short_object`** is true when the object's corrected length is
  under 1.5 times its largest width, so its length is closer to a diameter.
- **Morphology:** `width_mean_nm`, `width_median_nm`, `width_min_nm`,
  `width_max_nm`, `branch_points`, `endpoints`, `longest_path_um` (corrected) and
  `longest_path_raw_um`, `end_to_end_um`, `tortuosity`, `surface_area_um2`,
  `sphericity`. Names and units match the delivery `mitochondria.csv`.
  Widths are diameters of the largest sphere that fits, along the corrected
  centreline between the tips; an object about as long as it is wide has one
  width, its largest inscribed diameter, and a flattened object reads its thin
  dimension. Up to `morphology/7`, mean, median and minimum were far too small
  for short objects (a 300 nm sphere read about 140 nm). The web uses the same
  function as the stitching deliveries, so its values changed too; results that
  say `morphology/7` or lower are not rewritten and need a new run. Definition
  and accuracy: [stitching, Width accuracy](stitching.md#width-accuracy).

A value that is not available is `null` in JSON and empty in CSV, never 0:
labels skipped for the crop cap have no length or morphology; objects with no
skeleton (below the dust size) have no length, width, path or branch values, but
keep `surface_area_um2` and `sphericity`, which come from the mask.

The result's `method` is `morphology.METHOD_VERSION` (it starts `morphology/`).
Results written before this change say `TEASAR (kimimaro)` and their rows have
only `skeleton_length_um`; they are not rewritten. The UI labels their length
column as the raw cable length, and the browser export puts that value in
`length_raw_um` with the corrected and morphology columns empty.

`touches_edge` is true when a label's tight bounding box reaches any face of the
volume, which means at least one of its voxels lies on the boundary. One
boundary component flags the whole ID. Such objects are probably cut off by the volume edge, so their volume
and lengths describe only the visible part. The flag marks rows; it never
removes them or changes their values.

## One label, for the viewer

`GET /api/tasks/<id>/labels/<label_id>/measurements/`
(`annotation/label_measurement.py`) measures one label for the viewer's
**Details** panel. It and the full run both call `measurements.measure_label_crop`,
so their rows are identical. Access is `can_view_task`, as for `labels-summary`,
and it reads the same file (`_visible_label_path`: the working copy, or the
official label before a working copy exists). It never seeds or writes.

- The response has `row` (every `MitoMeasurement` field), `reason`,
  `voxel_size_nm_zyx`, `method`, `volume_id`, `volume_name` and `revision`, the
  token `label-ids` and Save responses carry. `row.skipped_reason` can also be
  `no_voxel_size` (count only, all physical values null) or `no_voxels`.
- Errors carry `detail`: 400 for `?submission=` and unreadable files, 404 for an
  unknown label, 409 when the file or voxel size changed while measuring, 503
  when busy or when kimimaro or the temporary folder is unavailable.
- Saves wait only while the crop is copied, not while it is measured.
- One measurement runs at a time **per web process**; a second request waits 3 s
  and then gets the 503. At most 256 rows are cached in memory, keyed by file
  version, label, voxel size and `METHOD_VERSION`.
- The first request in a process may scan the whole volume for its label index,
  as `labels-summary` does.

The browser keeps the list per task in memory (`features/viewer/labelDetails.ts`)
and decides from `revision` and each Save's `changed_label_ids` which rows are
out of date. **Measure selected** uses the same endpoint, one request at a time
with a 250 ms pause; a 503 or 409 is asked again up to five times over 30 s. The
limit of 200 per run is in the browser only. `ViewerReadApi.getLabelMeasurement` exists only on the signed-in
API; its absence is what hides Details on shares and snapshots.

## Scope and execution

Measurements cover the **whole label volume**, without task-range or ROI
clipping. They neither change labels nor save/submit/approve annotations.
Unsaved browser edits and submission snapshots are not measurement inputs.

The existing processing dispatcher executes `measure_mito` jobs; requests only
queue work. Only one queued/running measurement is allowed per volume. A source
file identity/size/timestamp and voxel-spacing check before and after execution
rejects changed inputs rather than publishing mixed results. Completed results
are marked historical when their inputs no longer match. CSV preserves the run,
source, spacing, threshold, timestamp and full-precision values.

Web runs limit each padded label crop to 8,000,000 voxels to bound skeletonization
memory. A label over the limit does not fail the run: its row keeps voxel count
and volume, has no lengths or morphology (`null` in JSON, empty in CSV) and records
`skipped_reason: "crop_limit"`. All other labels are measured normally, and the
UI states how many lengths were skipped. This replaces the earlier behavior, in
which one oversized crop failed the whole run; skipped rows are explicit, so a
result is never silently incomplete. The offline command has no crop cap; use it
for those lengths:

```sh
python manage.py measure_mito --volume 12 --out mitochondria.csv
python manage.py measure_mito --volume 12 --working --out draft.csv
```

Results are derivative JSON artifacts under `MITO_DATA_ROOT/processing_jobs/`.
Migration `processing.0003` only adds a job-type choice; no domain/data migration
is involved. Deploy the pinned Python requirements, apply that migration,
and reload the web service and restart its processing dispatcher. No feature flags
or annotation lifecycle settings change.

## Header detection caveat

Header reads are cached by path and modification time (`core/utils.py`). Rapid
in-place source rewrites that preserve that timestamp can return stale spacing,
including unknown values from an earlier header. Keep registered sources stable;
a maintainer can invalidate the process header cache or restart the process after
an external replacement. See [audit B09](../research/documentation-audit.md#english-documentation-follow-up--2026-10-09)
for the reproduced limitation and intermittent regression-test failure. This
cache caveat does not supply missing physical calibration.

## Export and provenance limits

Browser CSV columns, in order, are:

```text
volume_id,run_id,source,measured_at,voxel_size_z_nm,voxel_size_y_nm,voxel_size_x_nm,dust_size_voxels,label_id,voxel_count,volume_um3,length_um,touches_edge,skipped_reason,width_mean_nm,width_median_nm,width_min_nm,width_max_nm,branch_points,endpoints,longest_path_um,end_to_end_um,tortuosity,surface_area_um2,sphericity,short_object,length_method,length_raw_um,longest_path_raw_um
```

The per-label columns (from `label_id`) are `measurements.CSV_FIELDS` and follow
the delivery `mitochondria.csv`: the corrected length early, the morphology
columns in the delivery's order, the raw lengths last. `skeleton_length_um` is
not a CSV column (it equals `length_raw_um`, or is 0 where `length_raw_um` is
empty).

Browser export uses unrounded numeric values from the result. `touches_edge` is
`true`/`false`, or empty for results saved before edge reporting existed;
`skipped_reason` is empty unless a length was skipped. The offline command
exports the same per-label columns, from `label_id` on, with six significant
digits for physical values. It runs synchronously without a
ProcessingJob, web crop cap or before/after fingerprint check; keep inputs stable
and archive spacing/source/command separately.

Job config records source path, device/inode/size/mtime/ctime and effective spacing;
result JSON records timestamp, source, spacing, dust threshold, method and scope.
These are metadata fingerprints, not content hashes. CSV does not include the
full TEASAR parameters, software/dependency version or review-approval evidence.
The latest job per source is shown, so a failed newer run does not automatically
fall back to an older successful run. Changed input during execution fails without
publishing partial results; a completed stale result remains explicitly historical.

The padded crop spans all components sharing an instance ID, even distant ones;
the 8,000,000-voxel limit applies to its bounding-box volume, not foreground count.
The full label scan and input reader can also consume memory: this cap is not a
guarantee of total process memory. TEASAR uses the vendored helper's fixed parameters
(`scale=1.5`, `const=500`, `max_paths=50`, branching/border fixes); retain exact
`annotation/third_party/em_erl_skel.py` and kimimaro version for reproducibility.

`measure_morphology` does more per label than the bare cable length did (one
skeletonisation as before, plus marching cubes for the surface, a distance query
for widths and cross-sections at each end). On a synthetic 120 × 1000 × 1000
volume at (30, 8, 8) nm with 120 tube, branched and blob labels (median 77,000
voxels each), a web run took 37.5 s instead of 21 s on an Apple M2: 0.31 s per
label on average instead of 0.17 s (median 0.23 s instead of 0.13 s, slowest
1.06 s instead of 0.62 s), about 1.8 times as long. The 8,000,000-voxel crop
cap is unchanged.

## Deployment prerequisites

The web API pins measurement jobs to the local processing backend regardless of
`MITO_PROCESSING_BACKEND`; SAM2/GPU and SLURM are not used for skeletonization.
The dispatcher must run with kimimaro and dependencies installed. The release lock
pins kimimaro 5.8.5 and the conda manifest includes it. Current Docker profile
manifests omit it, and Compose does not start a dispatcher. Stock images therefore
do not provide a working measurement runtime for nonempty labels. Use a separately
validated release/conda measurement environment; do not treat HTTP queue success
as proof that a container can compute results. This configuration gap is recorded
in the [audit](../research/documentation-audit.md#ambiguities-and-suspected-implementation-bugs-no-runtime-changes).

Validation uses synthetic labels and isolated test storage. Never run a production
measurement as part of a development deployment smoke test.
