# Changelog

Notable user-facing and operational changes are recorded here. This project
follows semantic versioning for tagged releases.

## Unreleased

- New **Details** in the viewer: press Details on a row of the Labels list, or
  right-click a label there or on the image, to see that mitochondrion's
  measurements, in View and Annotate, and copy them into Excel or Google Sheets.
  Tick several labels and press **Measure selected** to measure up to 200 in one
  go. It measures the saved labels, marks
  numbers out of date when the label changes, and is not offered on public
  shares, hard-case share links or submission snapshots. IDs belong to one
  volume; for Nag they are not the IDs in the stitched delivery. New read-only
  endpoint `GET /api/tasks/<id>/labels/<label_id>/measurements/`; full-run
  results are unchanged.
- New command `stitch_length_review` writes an offline page that shows, for
  chosen stitched objects, the raw skeleton and the exact line `length_um` is
  measured on, with the number of disconnected pieces and through-holes, and
  collects a reviewer's answer per object. No measured value changes. A
  benchmark of rings and hooks is under "Known limits" in
  `docs/engineering/stitching.md`: closed rings read 0.91-1.63 of their true
  length.
- Measurements now report the corrected length: each row's `length_um` is the
  smoothed, end-capped length the stitching deliveries use, and the raw TEASAR
  cable length, which reads about a third long, is kept as `length_raw_um` for
  comparison. Rows also carry the morphology features (widths, branch points
  and endpoints, longest path, end-to-end distance, tortuosity, surface area,
  sphericity, `short_object`, `length_method`). Values that are not available
  are empty, not 0. `skeleton_length_um` is unchanged (the raw value) for
  existing readers. The browser export and `measure_mito` CSVs gain the new
  columns in the delivery's order and no longer have a `skeleton_length_um`
  column. Results from earlier runs are not rewritten; run again for corrected
  lengths. Web runs take about 1.8 times as long.
- Fix the surface-area / sphericity bias (method version `morphology/7`).
  Surface area is now measured after an isotropic 16 nm Gaussian, cut at the
  level that keeps the object's voxel volume, and sphericity uses the volume
  enclosed by that same surface, so it can no longer exceed 1 (it read up to
  5.85 in the p10 delivery). `surface_area_um2` keeps its meaning, but small
  objects (under about 2,000 voxels) now read a median 5-13 % larger and
  closer to the true area; larger objects change by 1-2 %. This change
  left lengths and widths alone (for widths see `morphology/8` below). See
  "Surface area and sphericity" in `docs/engineering/stitching.md`.
- Delivery format 3: `mitochondria.csv` gains `surface_volume_um3` (before the
  raw lengths), the volume enclosed by the surface that `surface_area_um2`
  measures, so the delivered `sphericity` can be reproduced from delivered
  columns and stays at or below 1. The README now says sphericity is computed
  from it and not from `volume_um3` (still the voxel-count volume, the one to
  use for volume), describes the 16 nm isotropic smoothing, and notes how
  `surface_area_um2` and `sphericity` changed since format 2. `stitch_deliver`
  refuses a `measurements.csv` written before this column; rerun
  `stitch_measure`.
- Delivery format 4: objects without a skeleton (every piece under the
  100-voxel dust size) get `length_status` = `no_skeleton` with empty
  `length_um` and `length_raw_um`, instead of `measured` with length 0. They
  drop out of `length_measured` and the `length_um_*` / `length_raw_um_*`
  statistics, and the new `summary.csv` metric `length_no_skeleton` (last)
  counts them. Applies to `stitch_deliver` and `measure_volume`. Anyone who
  filtered on `length_status == "measured"` to mean every valid object now
  needs `length_status != "skipped_too_large"`; the README says so.
  `measurements.csv` and the measurements themselves are unchanged.
- Fix `width_mean_nm`, `width_median_nm` and `width_min_nm` for short, round
  objects (method version `morphology/8`, delivery format 5). Up to
  `morphology/7` they were taken from skeleton points near the surface: a 300
  nm sphere read a mean of about 140 nm. They are now measured along the
  corrected centreline between the tips, and an object with nothing between
  its tips has one width, its largest inscribed diameter. On one real tile
  (1,030 objects of 500 to 250,000 voxels clear of its edge) `width_mean_nm`
  rose by a median 126 % for objects shorter than 1.5 times their largest
  width, 21 % at 1.5 to 2.5 times, 8 % at 2.5 to 4 times and 3 % for longer
  ones. The website's Measurements use the same function, so their widths
  change too. **Do not use these three columns from earlier results or
  deliveries;** run `stitch_measure` (or the web measurement) again.
  `stitch_deliver` refuses measurements made with an older method version.
  `width_max_nm`, lengths and every other column are unchanged. See "Width
  accuracy" in `docs/engineering/stitching.md`.
- Fix corrected lengths that counted a stretch twice, left the object or included
  scraps (method version `morphology/9`, delivery format 6). In wide or flat
  objects the measured line could turn back at its ends; it now runs once from end
  to end, stays inside, and goes once round a closed ring (`length_method`
  `wavefront` where another line replaced the skeleton's). Lengths, widths, counts,
  surface area and sphericity are of the largest connected piece only; the new
  columns `n_pieces`, `outside_largest_frac` and `fragmented` (5 % or more outside
  it) say what that leaves out. On one real tile of 1,010 objects 67 lengths
  changed by more than 2 % and the total fell by 1.6 %. Volumes, voxel counts,
  region fractions, contacts, positions and `core` are unchanged, and so are surface
  area, sphericity and `width_max_nm` of every object in one piece. The website's
  Measurements use the same function and change the same way. **Do not mix lengths
  from earlier results or deliveries with new ones;** run `stitch_measure` (or the
  web measurement) again. `stitch_deliver` refuses older measurements. See "Lines
  that turn back" in `docs/engineering/stitching.md`.
- Delivery format 7: mitochondria that stop at a tile border, very small ones and
  doubtful lengths are marked. The new command `stitch_border_stops` lists the
  objects that end exactly on the border between two tiles with nothing of them on
  the other side (`border_stops.csv`); `stitch_deliver` now needs its result for the
  current files, and such objects are no longer `core` (`stops_at_tile_border`).
  `stitch_deliver --min-voxels N` does the same for objects under N voxels
  (`too_small`; off by default). `--length-notes FILE` adds a reviewer's doubts about
  single lengths as `length_note` and `length_note_reason`; noted objects are left out
  of the length statistics in `summary.csv`, which counts them (`length_noted`) and the
  lengths it uses (`length_used`). All of them stay in `mitochondria.csv`.
  No measurement changed and `stitch_measure` need not be rerun. `measure_volume`
  gains the same columns: `too_small` is `false` and the others are empty
  (`stops_at_tile_border` too, since one volume has no tile borders to check).

## 1.2.0 - 2026-12-15

Release described in the PLOS Computational Biology Software article.

- Docker images now install kimimaro and tensorstore, so Measurements
  (skeleton length and large-volume measurement) also runs in the Docker
  deployment.
- License mitoCollab under the GNU General Public License v3 or later
  (GPL-3.0-or-later), copyright Boyu Shen and the mitoCollab contributors.
  `LICENSE` now holds the GPLv3 text; the README, contributing guide,
  third-party notices and release docs say so, and record Cellable-derived
  modules as the research group's own GPLv3 work.
- Add `stitch_export`: writes the stitched segmentation as a Neuroglancer
  precomputed layer (uint64 object IDs = the delivery's `mito_id`, dataset
  voxel coordinates, unsharded `compressed_segmentation`) for viewing and
  spot-checking seams. Uses tensorstore, already required; no new
  dependencies. The delivery README names the layer when one was exported.
  See `docs/engineering/stitching.md`.
- Add `stitch_carry_decisions` for stitching re-runs: after tiles are added or
  relabelled, it carries every earlier human seam decision that is still valid
  into the new run, reports the invalidated ones with reasons
  (`carry_report.csv`) and lists the candidates that still need review
  (`needs_review.csv`, for `stitch_review --only`). Tiles of different sizes
  sharing a seam were already supported and are now tested. Decisions now
  record which version of each tile they were made on (two new last columns
  of `decisions.csv`, `fingerprint_a` and `fingerprint_b`), and `stitch_objects`
  refuses to run when a tile changed since `stitch_ids` or since a decision
  was made. Decision files exported earlier need `--allow-unfingerprinted`.
  No new dependencies. See `docs/engineering/stitching.md`.
- Measurements (`stitch_measure`, `measure_volume` and the per-volume
  measurement): objects cut off at the edge of the data are now skeletonised
  whole. kimimaro's border handling rooted their skeleton on the cut face,
  which with the 500 nm invalidation left part of the object without a path.
  **`length_um` changes for objects that touch the data edge** (on one real
  tile: +16.5 % in total over 233 such objects, median +28 %, a few shorter);
  every other object is unchanged. TEASAR parameters and the vendored wrapper
  are untouched. `tortuosity` is now also given for `centre_curve` objects.
  Method version `morphology/6`. See `docs/engineering/stitching.md`.
- `stitch_measure` and `measure_volume`: new trial option `--teasar-const NM`
  (default 500, unchanged results). A lower value skeletonises shorter side
  arms. The value is logged, recorded in `measure_run.json` and stated in the
  delivery README when it is not 500. `stitch_measure --compare-teasar-const NM`
  also writes `measurements_teasar<NM>.csv` (every object skeletonised again at
  that const, same columns), and the new `stitch_const_review` builds an
  offline review page for the core objects whose skeleton differs between the
  two. No new dependencies. See `docs/engineering/stitching.md`.
- Stitching and `measure_volume`: `length_smoothed_um`,
  `longest_path_smoothed_um`, `end_to_end_um` and `tortuosity` are now
  measured tip to tip. Each skeleton end is replaced by the object's own
  centreline, followed from cross-section centre to cross-section centre
  round any bend to the surface (a skeleton stops beside the tip, a little
  early). An unbranched object too short for that is measured along the same
  kind of curve through its centre. The new last column `length_method` says
  which (`skeleton` or `centre_curve`; `summary.csv` counts both), and
  `tortuosity` is empty for centre-curve objects. Straight objects now have a
  tortuosity of 1.00-1.03 (was 1.02-1.10), objects lying along Z no longer
  read 2-9 % short, and short bent objects read 2 % short on average instead
  of 5 %. Ends at the edge of the data are not extended. `length_um` is
  unchanged. Method version `morphology/5`. Expect `length_smoothed_um` to
  change by a few percent against `morphology/3` (-0.8 % in total, -2 % at
  the median, on the one real tile measured). See
  `docs/engineering/stitching.md`.
- Add morphology columns to `stitch_measure`, `measure_volume` and the
  delivery (`mitochondria.csv`, appended after the existing columns): width
  mean/median/min/max from an anisotropic Euclidean distance transform sampled
  along the skeleton (not kimimaro's radius), branch point and endpoint counts,
  longest path, end-to-end distance, tortuosity, surface area and sphericity.
  Also adds `length_smoothed_um` (and its three `summary.csv` statistics):
  the same skeleton's length after smoothing each branch, because the raw
  cable length reads 6-40 % long on anisotropic voxels; `length_um` is
  unchanged. `tortuosity` is the smoothed longest path over its end-to-end
  distance (`longest_path_smoothed_um` is a column too). `short_object` flags
  objects whose smoothed length is under 1.5 times their largest width, where
  a skeleton length is unreliable (counted in `summary.csv`). Both commands now
  always log the voxel size they use and a method version string, which is
  also written to `measure_run.json` and the delivery README. No new dependencies,
  no database, API or UI changes. See `docs/engineering/stitching.md`.
- Add `measure_volume`: measures mitochondria in one large, already-stitched
  Neuroglancer precomputed volume (first use: p7) and writes the same delivery
  files as `stitch_deliver` (`mitochondria.csv`, `summary.csv`, `excluded.csv`,
  `README.md`) plus `measure_run.json`. It visits only existing chunk files,
  measures cable length with the per-volume code, takes the voxel size
  explicitly and records when it overrides the volume's metadata. New
  dependency: `tensorstore` (Apache-2.0). No database, API or UI changes. See
  `docs/engineering/stitching.md`.
- Make offline stitching region-aware (optional): `stitch_ids --regions` pairs ROI
  masks to tiles by box and counts each label's voxels inside; candidates gain
  `in_region`; `--region-only` on `stitch_review`, `stitch_auto_decisions` and
  `stitch_measure`; measurements gain `region_voxels`, `frac_in_region` and
  `crosses_region_boundary`. In region-only mode, unresolved contacts count when
  either label's object reaches into the region. `stitch_measure` also writes
  `unresolved_candidates.csv` for a second `stitch_review --only` round. Outputs
  without `--regions` are otherwise unchanged. See `docs/engineering/stitching.md`.
- Add offline cross-tile stitching phase 6, `stitch_measure`: per-object volume,
  TEASAR cable length from the existing measurement code on masks assembled
  across tiles, and edge flags where any tile face without a neighbouring tile
  is a volume edge. Add `stitch_auto_decisions` (one-to-one rule with
  thresholds, reproducible spot-check samples) and `stitch_review --only`.
  `stitch_objects` now also writes `decisions_resolved.csv`. No database, API
  or UI changes. See `docs/engineering/stitching.md`.
- Add offline cross-tile stitching phases 4-5: `stitch_review` builds a
  self-contained yes/no review page (EM crops with both labels outlined,
  keyboard controls, saved progress, decisions.csv export/import, `--shard`),
  and `stitch_objects` joins accepted merges into objects with union-find.
  No database, API or UI changes. See `docs/engineering/stitching.md`.
- Add offline cross-tile mitochondria stitching phases 1-3:
  `stitch_inventory` (tiles, seams, overlaps, gaps, missing positions),
  `stitch_ids` (deterministic uint64-range global IDs) and
  `stitch_candidates` (label pairs touching across seams, read from the two
  facing planes only). No database, API or UI changes. See
  `docs/engineering/stitching.md`.
- Add primary-manager-controlled assistant-manager grants, dual-role account
  dropdown/workspace switching and a dedicated People roster. Preserve annotator
  identity and enforce the selected role on backend requests. Keep ordinary
  annotator People pages free of Time reports. Assistant managers has its own
  collapsible roster without Time; person roles appear once, and account-access
  controls sit last, separated from annotation time.
- Align onboarding, terminology, user workflows, contribution/security guidance,
  research methods and rollout documentation with Extensions and dual roles.
  Record a history-backed documentation audit and validation limits.


### Changed

- Added selective progressive disclosure for grouped People rosters, multiple
  teams and multiple datasets. Profiles, singleton records, reports and forms
  remain directly visible. Collapsing retains drafts; refreshes preserve expanded
  content. Existing permissions and destructive confirmations remain.

- Moved Measurements into the rightmost project **Extensions** tab for every
  role. A typed registry lists enabled research tools and loads only the selected
  workspace. Old Measurements links retain their volume selection. Added English
  user instructions and guidelines for registering or disabling extensions;
  measurement APIs, permissions and scientific computation are unchanged.

- Grouped environment templates under `config/env/` and release dependencies
  under `requirements/`, updating setup and deployment references. Actual env
  files and dependency versions are unchanged. Makefile now runs backend tests
  from their discovery directory and names the production build explicitly.

- Consolidated maintained documentation under `docs/`, with English onboarding,
  a glossary, code-reading guides, a Measurements user guide, and a local-link
  checker. Old document paths remain as forwarding pages; runtime paths and
  application behavior are unchanged.

- **NIfTI uses the same `(Z,Y,X)` on-disk axis order as HDF5 and TIFF.** The
  reader no longer treats nibabel arrays as medical `(X,Y,Z)` and transposes
  them. Pixdim is read as `(Z,Y,X)` to match HDF5 `element_size_um`. Legacy
  NIfTI-only working-label reverse-axis workarounds are removed so every format
  follows one contract. Re-register (or re-detect shape on) existing NIfTI
  volumes that were ingested under the old transpose.

### Fixed

- Restored the Track panel layout fix omitted from `main`: range labels and
  controls no longer overlap, narrow rails stack appropriately, and queued
  prompts scroll without covering the preview review controls.


- Volume metadata drafts survive pyramid-status refreshes and refresh failures.
  Automatic polls wait for the previous refresh to settle, and status-only
  updates no longer reload the project's full task list.
- Measurement setup preserves the selected label source through voxel-size
  saves and volume-list refreshes. Changed calibration clears cached results
  before refetching freshness; failed refreshes cannot leave that old result
  displayed with its previous current status. Saves do not automatically run
  measurements.


- **Point Mask could 500 on the first click after a worker booted.** Two
  gunicorn threads in one worker (a warm plus the click) could each build a
  `SAM2ImagePredictor` on the shared CUDA model without holding the image
  lock; the race threw, the UI alerted `Server error (500)`, and a later
  click worked once only one predictor existed. Predictor creation now
  happens under the same lock as encode/decode. Transient GPU load failures
  (OOM while several workers start) are no longer sticky for the life of the
  worker, checkpoint loads are serialized across workers, and a CUDA
  `RuntimeError` during predict returns 503 so the client can retry once —
  happy-path prompt latency is unchanged. Production runs two gunicorn
  workers instead of three on the 11 GiB GPU so concurrent model loads fit.

- **Deleting a project, dataset or volume left its generated files on disk.**
  The rows went, but the working mask, lifecycle sidecar, pyramids, SAM feature
  caches, Track preview snapshot, approved labels and submission uploads stayed
  — on production, 1 GiB under a project whose datasets were all gone. They are
  now removed once the delete commits. A deleted dataset's or project's folder
  goes entirely; a dataset or project folder whose row still exists stays, with
  its emptied artifact subfolders removed. A volume renamed to `<stem>_v<id>_mask.tif` also takes its earlier un-suffixed
  draft, unless a surviving volume in that folder still uses the name. Never
  removed: a registered image, label or region mask (even one stored inside the
  data root), anything a surviving volume still references, anything outside
  the data root, and symlinks. A failure to remove a file is logged; the delete
  itself still succeeds.

- **The manager's home fired 415 database queries to draw 35 rows.**
  `/api/submissions/` embeds each row's whole task, and the task serializer
  walks that task's submissions and every review on them — but the view never
  prefetched that chain, so it cost one query per task per relation. The
  constants `ProjectTasksView` already used were sitting in the same file.
  Measured against production data: **415 queries / 569 ms → 53 / 147 ms.**
  `MyCompletedTasksView` (the annotator's Done tab) had the same gap and the
  same fix. Both grew linearly with the queue, so the backlog was making it
  worse every day.

- **Application artifacts could land unreadable at `0600`.** See the entry
  below; the same atomic-write flaw is fixed at both sites.

- **Development ran a different application from production.** Nine
  `FEATURE_*` settings are on in production through
  `MITO_UPGRADE_PROFILE=production_integrated_v1`; development set no profile
  at all, so every one of them defaulted **off**. The browser half diverged the
  same way — `npm run build:production` enables the chunk pull queue and the
  chunk renderer, `npm run dev` did not, so local work exercised an image path
  nobody ships. Both are now aligned, and `docs/development.md` records the
  rule. Four dead flags for modules removed in September
  (`FEATURE_NOTIFICATIONS`, `FEATURE_MILESTONES`, `FEATURE_QUALITY_METRICS`,
  `FEATURE_INSTANCE_ANNOTATION`) referenced no code and are gone.

### Changed

- **Point Mask, Box Mask and Boundary run on SAM 2; EfficientSAM is removed.**
  They share Track's loaded SAM 2 weights rather than holding a second copy.
  There is no fallback model: if SAM 2 cannot load, the tools answer 503 and
  manual annotation is unaffected. EfficientSAM, its ONNX weights and the
  onnxruntime dependency are gone.

- **Point Mask is anchored on the click.** SAM 2's candidates are filtered to
  components containing a positive click and chosen by a size-bounded ladder
  (`MITO_AI_MASK_MAX_PLANE_FRACTION`, then
  `MITO_AI_MASK_FALLBACK_MAX_PLANE_FRACTION`, then the smallest candidate under
  a hard cap). The hover tip is display chrome only and is never sent as a
  prompt. The proposal is drawn at display resolution — a translucent green
  fill with a white outline — instead of a plane-sized image stretched with
  CSS `pixelated`, which produced false scanlines.

- **Errors no longer insert text into the page.** A failed action opens one
  native popup (a repeat of the message just dismissed is dropped); hints and
  automatic fallbacks say nothing.

- **First load no longer ships a 3-D engine to people reading lists.** The
  annotation canvas imports `Labels3DPanel`, which imports the whole of
  `three`, so every page paid for it. The canvas-bearing routes (viewer,
  editor, hard case, the three share pages) and the data-registration wizard
  are lazy now, and `three` is its own named chunk. **Entry bundle 1,057 kB →
  342 kB (gzip 296 kB → 104 kB).** Nothing inside the viewer changed.

- **The interface is reorganised around one primitive: a unit of work.** A task
  is a proposed change that gets submitted and reviewed, a hard case is a
  numbered, stateful, discussable thing, and a project contains both. They now
  look like it.

  - **One list, everywhere.** `WorkList` replaces four separate implementations
    of "rows of work" — the task table, the hard-case list, and the inline
    tables on the project list and the manager dashboard. Every row carries a
    state dot with an accessible label, a title, `#id`, the most recent event
    and who did it, and its person. Every list can be filtered by state,
    assignee, author, category and free text, all client-side over rows already
    fetched, with the filter held in the query string so a narrowed view is a
    link you can send.
  - **One home.** `/` is the personal home for every role, replacing the
    manager, annotator and requester dashboards. Each tab is a saved query over
    the same list, using the same calls those three pages already made. The
    manager's left "attention rail", which duplicated two of its own tabs as
    links, is gone: the count on a tab is the signal.
  - **A project is six nouns.** Overview · Data · Tasks · Cases · People ·
    Settings. "Assign" was a verb among nouns and is now a bulk action inside
    the Tasks list, working on the rows you select. "Activity" was a junk
    drawer: its hard cases became Cases, its workload table moved to Overview.
  - **A task page is a timeline with a sidebar**, and the thing you must do next
    is at the end of it. Its history is assembled from fields the task API
    already returned — no new endpoint, no new field. The canvas is a sibling
    tab rather than something further down.
  - **A hard case page is the same skeleton**: title, `#id`, state, the
    discussion with its reply box at the end, and metadata in a sidebar, with
    the canvas above.
  - **A submission is reviewed on its task's own page.** Reviewing on a separate
    route meant reading the history in one place and acting in another, then
    being redirected to a dashboard root — seven times, for a manager working
    through eight submissions. `/submissions/:id/review` still resolves; it
    redirects onto the task.
  - **Actions moved to the scope of what they change.** Page headers carry
    identity and navigation only. Edit and Share live in Settings, Delete in a
    bordered Danger zone, "Add data" is one primary button on the Data tab, and
    volume metadata is edited in place instead of behind an edit mode. `View`
    and `Annotate` remain the most prominent control on a task page.
  - **Every detail page carries a breadcrumb**, and no action redirects to a
    role home. Reviewing leaves you on the task with the result visible and the
    next waiting submission one click away.
  - The navbar is four entries — Home, Projects, People, and you. `Register
    Data` moved to the pages that own it, and Hard Cases left the top level: a
    case belongs to a project, and Home surfaces the ones that concern you.

  No model, table, column or migration changed. Everything above is presentation
  and list/detail routing over data the API already returned.

### Added

- **Hard cases carry a category.** Recording one now asks what kind of problem
  it is — uncertain, needs split, needs merge, not a mitochondrion, cut off by
  the volume boundary, or other — and the inbox filters and counts by it. The
  category is editable afterwards from the same dialog as the note, under the
  same permission.

  Blank is a real value: the 35 cases recorded before this field existed carry
  none and list as **Uncategorised**, and clicking the selected chip again
  clears it back. A reason nobody is sure of is better recorded as absent than
  guessed.

### Changed

- The login page opens on the **Annotator** tab, and Annotator is listed first.
  Development and deployed builds share one page, so both change.

### Fixed

- **18 tests left stale by `63ce567`.** That commit made two deliberate
  behaviour changes and left the tests asserting what it replaced:
  `unique_registered_image_per_dataset` (`volumes/0012`) forbids two volumes in
  one dataset sharing an `image_path`, but fifteen fixtures still reused one;
  and `_seed_working_label` now refuses an unreadable or shape-mismatched
  registered label instead of silently starting empty, which three tests still
  contradicted. Two of the three could not run at all, because `h5py` was
  absent from the environment despite being declared in `environment.yml` —
  leaving the HDF5 and NIfTI read paths unverified while the suite looked green.

- **The viewer's layer field could silently discard a typed layer.**
  `CommitNumberInput` kept a local draft so a controlled re-render could not
  fight the user mid-edit, but re-synced it from the prop unconditionally — so
  a background update landing between a keystroke and Enter/blur replaced what
  had been typed, and the commit applied the old number. The draft is now held
  while the field has focus.

- **The frontend suite is no longer load-dependent.** `scrubBenchmark.test.ts`
  asserted wall-clock p95 from inside the ordinary suite (now behind
  `MITO_RUN_BENCH`, reachable via `npm run bench:phase13`); vitest's 5 s
  `testTimeout` collided with Testing Library's async budget, masking what a
  slow wait was waiting for (now 20 s against 5 s); and one test synchronised
  on the slice image before asserting on the layer field, which updates a
  commit later.

### Decided

- **The two label-seeding policies diverge on purpose.** `_seed_working_label`
  refuses an unreadable registered label; `_load_or_init_label` starts empty.
  That is safe because of call order: the strict one is the editor's entry
  point, the lenient one runs only from SAM2 tracking, and tracking needs
  prompts which need the editor. Both halves are documented in place and locked
  by `annotation/test_seeding_policy.py`.

## 1.1.5

- Current production release baseline.

## Unreleased

### Added

- **Per-instance annotation.** `annotation.LabelInstanceAnnotation` records a
  mitochondrion's morphology (normal, elongated, fragmented, swollen, donut,
  mega, cristae loss, mitophagy) and independent QA flags (uncertain, boundary
  truncated, needs split, needs merge, false positive) for one label id in one
  volume, with an Instance details panel in the Annotate view. Purely additive:
  an absent row means "not annotated", so every existing volume is valid with
  no rows, and a row that would carry nothing is deleted rather than stored.
  Behind `FEATURE_INSTANCE_ANNOTATION`.
- **Inbox.** `accounts.Notification` plus a navbar bell and `/inbox`. Written
  by the service layer on assignment, submission, review decision, hard-case
  reply, and quality flag; nobody is notified about their own action. The
  `FEATURE_NOTIFICATIONS` flag gates the read endpoints only — recording
  continues while it is off, so enabling it later reveals the accumulated
  history rather than an empty inbox.
- **Milestones and delivery analytics.** `projects.Milestone` with dated
  targets, plus burndown, throughput, per-annotator productivity, and an
  attention queue on a new project **Delivery** tab. Progress is recomputed
  from tasks on every read and never stored. Behind `FEATURE_MILESTONES`.
- **Measured quality.** `annotation.QualityScore` records Dice, IoU, precision,
  recall, instance F1, false merges, false splits, and variation of information
  between a submission and a trusted reference. Two sources, neither of which
  costs extra annotation: a gold-standard volume scored against an
  already-approved submission, and the difference between what an annotator
  submitted and what a reviewer actually approved. Surfaced on the review page,
  a person's page, and a project **Quality** tab. Behind
  `FEATURE_QUALITY_METRICS`.

### Changed

- The login page now opens on the **Annotator** tab, and Annotator is listed
  first. Development and deployed builds share one page, so both change.
- `AnnotatorProfile.quality_score` is now derived from measured gold-standard
  scores instead of being a permanent `0.0`. A person with no scored
  submissions reports "not measured", never zero.

### Added (second pass)

- **The remaining notification verbs now have emission points.** `TASK_WITHDRAWN`
  fires from `withdraw_project_assignments`, `HARD_CASE_OPENED` / `HARD_CASE_REPLIED`
  from hard-case creation and replies, and `DEADLINE_APPROACHING` /
  `MILESTONE_AT_RISK` from a new `notify_deadlines` management command. All five
  were defined and documented but written by nothing; a test now asserts that
  every verb in the vocabulary is reachable.
- **`prune_notifications`** — deletes read notifications past a retention
  window. Unread rows are never deleted however old, because they are still
  owed to somebody.
- **`GET /api/delivery/`** — the throughput, productivity, and attention panels
  across every project, and an **Attention** tab on the manager dashboard that
  reads it. `core.statistics` already accepted `project=None`; nothing exposed
  it, so finding the overdue project meant opening each one in turn.

### Added (third pass)

- **Gold-standard configuration UI.** A manager-only card on the volume page
  marks a volume as a known test and picks the approved submission it is scored
  against, backed by a new `GET /api/volumes/<id>/approved-submissions/`. The
  backend switch existed but nothing called it, so the whole gold-standard half
  of the quality module was unreachable outside `curl`. The card is hidden
  entirely from non-managers — an annotator who could see it would know they
  were being tested, which is the one thing a gold standard must not reveal.
- **Milestones can be edited.** Inline name / due date / target editing on each
  row; previously they could only be created and deleted. Removal now asks for
  confirmation first.

### Fixed (found by enabling the flags)

- **One test depended on the host's `.env`.**
  `accounts.test_notifications` asserted the disabled-API path by relying on
  `FEATURE_NOTIFICATIONS` defaulting to off, so it began failing the moment the
  flag was enabled in a developer's environment. It now pins the flag
  explicitly and passes with the flags both on and off. The full suite was run
  in both configurations to confirm nothing else was ambient.

### Decided

- **The two label-seeding policies diverge on purpose.** `_seed_working_label`
  refuses an unreadable registered label; `_load_or_init_label` starts empty.
  That is safe because of call order, not coincidence: the strict one is the
  editor's entry point, the lenient one runs only from SAM2 tracking, and
  tracking needs prompts which need the editor — so a corrupt label is stopped
  before the lenient branch can be reached with no working copy. Both halves
  are now documented in place and locked by `annotation/test_seeding_policy.py`,
  so the divergence is a recorded decision rather than an open question.

### Fixed

- **18 stale tests from `63ce567`.** That commit made two deliberate behaviour
  changes and left the tests asserting what it replaced:
  - `unique_registered_image_per_dataset` (`volumes/0012`) forbids two volumes
    in one dataset sharing an `image_path`. Fifteen fixtures across
    `volumes.test_region_pyramid`, `test_pyramid_build`, and
    `test_chunk_service` still created a second volume reusing the first's
    path. Each now registers its own image, as production does.
  - `_seed_working_label` now refuses an unreadable or shape-mismatched
    registered label instead of silently starting an empty working copy. Three
    tests still asserted the old lenient behaviour and now assert the refusal,
    with the reasoning recorded: a silent empty seed on a proofreading volume
    hands the annotator a blank mask where a prediction should have been.

  Two of the three policy tests live in `annotation.test_hdf5_source` and could
  not run at all, because `h5py` was absent from the environment despite being
  declared in `environment.yml`. The other sixteen failed on PostgreSQL as well
  as sqlite.

- **The viewer's layer field could silently discard a typed layer.**
  `CommitNumberInput` keeps a local draft so a controlled re-render cannot
  fight the user mid-edit, but it re-synced that draft from the prop
  unconditionally — so a background update landing between a keystroke and
  Enter/blur replaced what had been typed, and the commit applied the old
  number. The draft is now held while the field has focus and reconciled on
  blur. Rare by hand, reliable under load, and it is what made one viewer test
  flaky.

- **The frontend suite is no longer load-dependent.** Three causes:
  `scrubBenchmark.test.ts` asserted wall-clock p95 against a fixed 100 ms gate
  from inside the ordinary suite (now behind `MITO_RUN_BENCH`, reachable via
  `npm run bench:phase13`); vitest's 5 s `testTimeout` collided with Testing
  Library's async budget so a slow wait was killed before it could report what
  it was waiting for (now 20 s against 5 s); and one test synchronised on the
  slice image before asserting on the layer field, which updates a commit
  later. Measured 0 failures in 12 consecutive full runs, against a
  reproducible failure before.

### Notes

- `docs/development.md` now records two traps this uncovered: Django test
  discovery from the repository root finds **zero** tests and exits `0`
  (indistinguishable from a pass), and an environment missing `h5py`/`nibabel`
  silently leaves the HDF5 and NIfTI read paths unverified.
- All four features default to **off**; an existing deployment upgrades to
  identical behaviour. Every new route is registered unconditionally and
  returns `503` when its flag is off, so a misconfiguration is distinguishable
  from a routing typo.
- All migrations are additive — every new column is nullable or defaulted, no
  existing column is altered or dropped, and no data is rewritten.
- New invariant documented in `docs/product-invariants.md`: **unmeasured is
  never zero.** Unknown quality metrics, unknowable legacy annotation time, and
  unclassified instance morphology all render as an em-dash, never as `0`.
