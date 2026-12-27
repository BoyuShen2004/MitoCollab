# 9. Measurements: analyze saved labels

Open **Project → Extensions → Measurements** and select a volume.
The volume detail page's **Measurements** shortcut opens the same extension with
that volume selected. Old project Measurements links also open this workspace.
See [Extensions](extensions.md) for discovery and access.

Managers can start a run, including assistant managers using the **Manager**
workspace. In **Annotator** mode, the same dual-role account has ordinary read/
export access to permitted volumes. Authenticated users with volume-view access
can read results and export CSV.
Public shares do not expose measurements.

## Run measurements

1. Select a volume and wait for physical voxel size detection. Registered values
   take priority; supported source-file metadata supplies missing axes.
2. Check Z, Y and X in **nm**. Obtain missing values from acquisition records;
   do not guess. After manual changes, press **Save voxel size**.
3. Choose **Official label** or **Saved working draft**. The latter excludes
   pending edits still held only in the browser.
4. Press **Run measurements** and wait for the processing job to finish.
5. Inspect results per label ID or export CSV. Changing volume or source selects
   that combination's latest job and result.

Complete detected spacing can be used immediately. Detection does not write
registered metadata. **Save voxel size** updates spacing metadata only;
measurements do not save labels, submit work or approve tasks. Saving voxel size
or refreshing the volume list keeps your selected measurement source. Unrelated
list refreshes also keep pending spacing edits. Changing to another volume
starts its own setup. After spacing changes, results are fetched again so their
current or outdated status reflects the saved metadata.

The official label is the current reference: it may be an initial registered
label, an approved submission snapshot or a saved draft promoted during
[working-team withdrawal](03-people-and-assignment.md#working-team-changes-and-withdrawal).
The name does not guarantee review approval. Submission snapshots cannot be
selected directly as measurement sources; approval must first install a
snapshot as the official label, or use an existing official/working file.

Only one measurement may be queued or active per volume, including across the
two sources. If inputs change before or during execution, the job fails without
publishing partial results. Ensure label saves have finished before retrying.

## Understand the results

- **Voxel count:** number of voxels with this ID.
- **Volume (µm³):** voxel count multiplied by calibrated voxel volume.
- **Length (µm):** the object's length along its centreline, following its
  bends, rather than the straight-line distance between its ends. It is
  corrected for two effects of measuring on voxels: the skeleton steps from
  voxel to voxel instead of running smoothly, and it stops short of rounded
  ends. This is the same length the stitching deliveries report.
- **Raw cable length (µm):** the uncorrected skeleton length, which earlier
  results reported as **Skeleton cable length**. It is kept only for comparison
  and reads longer, typically about a third longer on 30 × 8 × 8 nm data. Use
  **Length** for analysis.
- **Touches edge:** **Yes** when the object reaches a face of the volume. It is
  probably cut off there, so its volume and length cover only the visible part;
  decide whether to exclude such objects or report them separately. **—** means
  the result was computed before this column existed; run again to fill it in.
- **Skipped (too large)** in the length columns: the object is too large for
  web skeletonization. Its voxel count and volume are still reported; ask the
  maintainer for an offline measurement of its length.
- **No skeleton** in the length columns: the object is smaller than 100 voxels,
  so it has a volume but no length. Results from before corrected lengths
  showed 0 here.

Results measured before corrected lengths show a single **Skeleton cable
length** column: that is the raw length. Run measurements again to get the
corrected length.

**Lengths changed.** A label can consist of several disconnected pieces. Its volume
counts all of them; its lengths, widths, surface area and sphericity now describe the
largest piece only. The exported CSV says how many pieces there are (`n_pieces`), what
share of the voxels is outside the largest (`outside_largest_frac`), and flags labels
where that is 5 % or more (`fragmented`): these can be two mitochondria under one ID.
Lengths of wide, flat and ring-shaped objects that counted a part twice are corrected.
Volumes and voxel counts did not change. Run measurements again to get the new values.

**Widths changed.** The mean, median and smallest width in results from before
this correction are far too small for short, round objects. Run measurements
again before using them. Largest widths and lengths did not change. A width is
the diameter of the largest ball that fits inside the object: for a round object
its diameter, for a flattened one its thin dimension.

The line above the table counts skipped lengths and objects touching the edge.
Exported CSV includes both as `touches_edge` and `skipped_reason` columns. It
also has `length_um` (the corrected length), `length_raw_um` (the raw length),
and shape features: widths, branch points and endpoints, longest path,
end-to-end distance, tortuosity, surface area, sphericity, `short_object`
(objects about as wide as they are long, whose length is closer to a diameter)
and `length_method`. Empty cells mean the value is not available, not zero. The
columns and their order match the stitching delivery's `mitochondria.csv`; see
the [measurement implementation](../engineering/measurements.md#length-corrected-and-raw).

For example, with Z/Y/X spacing of 30/16/16 nm, 100 voxels occupy
`100 × 0.03 × 0.016 × 0.016 = 0.000768 µm³`.
This illustrates unit conversion; it is not a recommended spacing value.

Measurements cover the whole label volume without ROI or task-range clipping.
Disconnected regions sharing one ID count together for volume; lengths, widths and
surface are of the largest one. Components smaller
than 100 voxels count toward volume but are excluded from skeletonization, so
an object made only of them has a volume and no length.

## Measure mitochondria in the viewer

To check a single label without a full run, press **Details** on its row in the
Labels list, or right-click the row or the label on the image and choose
**Details**. Anyone signed in who can open the task can
do this; no manager run is needed. The numbers are the same as a full run on the
saved working draft gives for that label.

- **Saved labels only.** Numbers are from the last save. With unsaved edits the
  panel says so; save, then press **Refresh**. A label you have drawn but not
  saved cannot be measured yet.
- **Out of date.** When the saved label changes after it was measured, its row
  is marked **Out of date** and its numbers are struck through until you press
  **Refresh**. If someone else saved, or it is unclear what changed, every row
  is marked. Changes made by someone else are noticed when the viewer next
  loads a layer or refreshes the Labels list, not the moment they happen.
- **Remarks.** The panel says in words when an object reaches the edge of the
  volume, is too large to measure here, is too small for a length, or is in
  separate pieces that may be two mitochondria under one ID.
- Most labels take about a second. A very large, solid one can take half a
  minute or more.
- **—** means the value is not available. It never means zero.
- Without a voxel size only the voxel count is shown.

**IDs belong to one volume.** The mito ID here is the label ID in this volume.
The same number in another volume is a different object. For Nag, these IDs are
also **not** the `mito_id` values of the stitched delivery, which were given to
objects after joining tiles. Do not match the two tables by ID.

### Measure several at once

1. In the Labels list, tick the mitochondria you want. Shift-click ticks
   everything between two rows. **Select all shown** ticks every label listed
   under the current tab, search and filters, also those you would have to
   scroll to. Ticking does not change the active label or the layer.
2. Press **Measure selected**. The Details panel opens and lists them one by one.

- Rows that are already measured and up to date are skipped. Out-of-date rows are
  measured again.
- The panel shows progress, such as **12 of 40**. **Stop** ends the run and keeps
  the finished rows. **Copy All Mito** is off until the run ends.
- You can keep annotating. If you save, the rows of the labels you changed are
  marked out of date. Closing the panel does not stop the run: press
  **Measuring** in the Labels list to see it again. Opening another task,
  switching between View and Annotate, or leaving the page stops it.
- If the server is busy, the run waits and tries again. If one mitochondrion
  fails, the run carries on, then lists the IDs that failed with **Try again**.
- One run measures at most 200. For more, ask a manager to run the full
  measurement on the Measurements page and export a CSV.

### Copy into a spreadsheet

Each mitochondrion you measure is added to a list for the task, one row per ID.
Remove a row with **✕** or empty the list with **Clear all**. The list is kept
while you move between View and Annotate, and is lost when you reload or close
the browser page.

The copy buttons stay at the top of the panel while the values scroll.
**Copy This Mito** and **Copy All Mito** copy tab-separated text for Excel or
Google Sheets: click a cell and paste. **Include headers** adds a first row with
names and units. Columns are volume name, mito ID, volume (um3), length (um),
mean and largest width (nm), surface area (um2), sphericity, tortuosity, branch
points, voxel count, touches edge, and a note with the remarks above. Rows are in
order of mito ID.

- Measurements are rounded to 6 significant digits. Mito ID, voxel count and
  branch points are exact.
- Values that are not available are empty cells.
- Numbers use a decimal point and no thousands separators. If your spreadsheet
  is set to decimal commas, change its locale before pasting.
- A volume name starting with `=`, `+`, `-` or `@` gets a leading apostrophe so
  that it is not run as a formula. Excel may show the apostrophe.
- **Copied** appears only when the browser confirms it. If copying is blocked,
  the text is shown selected under the buttons: press Ctrl+C (⌘C on a Mac).

## Recover from failures or outdated results

| Symptom | Check / recovery |
| --- | --- |
| Missing spacing or disabled Run | All three axes need real positive spacing; save manual changes and check that your account is a manager |
| No label available | Check that the chosen source exists and the working draft has been saved |
| Stays queued or Measurement failed | Ask the maintainer to check dispatcher job types and kimimaro dependencies. Current Docker images omit kimimaro and Compose starts no dispatcher. Repeatedly queueing work will not fix this |
| Skipped (too large) in the length column | Each padded object bounding box in the web path is limited to 8,000,000 voxels. Other objects are still measured; ask the maintainer to measure the skipped lengths offline |
| Details says another label is being measured | The server measures one label at a time. Wait a moment and press **Try again** |
| Details says the labels changed while measuring | A save landed during the measurement. Press **Try again** |
| Details says measuring is not available on this server | Ask the maintainer to check the kimimaro installation or the temporary folder |
| Outdated result | Labels or spacing changed. Verify the source and run again |

For method limits, provenance and offline commands, see the
[measurement implementation](../engineering/measurements.md).

[User guide](../user-guide.md) · Previous: [Collaboration and safety](08-collaboration-and-safety.md)
