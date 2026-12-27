# 4. Viewer and volume inspection

[User guide](../user-guide.md) · Previous: [People and assignment](03-people-and-assignment.md) · Next: [Annotation tools](05-annotation-tools.md)

## View versus Annotate

**View** is read-only. **Annotate** mounts the editing controls only when the
current account, assignment, and task state allow changes. Requesters and public
visitors remain read-only. Use View for inspection and review when no draft
change is intended.

The viewer may show a submitted snapshot, the saved working label, or the
official label depending on the entry route. Task-header **View** uses the saved
working state when available; **View this submission** reads that snapshot. Read the page header
and submission context before comparing results.

## Navigate a 3-D volume

- Switch among z, y, and x axes to inspect axial, coronal, and sagittal planes.
- Use the layer control for precise one-based layer navigation; the underlying
  array convention is `(z, y, x)`.
- Pan and zoom to inspect boundaries. A tool-specific cursor may replace pan
  while an editing tool is active.
- **Jump to region** moves to the nearest ROI-occupied plane of the current axis;
  it is disabled if already there or if the mask is empty.
- Links created from a viewer can preserve axis, coordinates, and active label.

Changing axis changes the displayed plane; it does not transpose or rewrite
the registered data.

Layer controls are one-based. Stored viewer-context/API coordinates are zero-based
`z`, `y`, `x` voxel indices; axis chooses which coordinate is the displayed layer.
Focused-label links can restore coordinates and solo the referenced ID. These
links preserve view context, not access permission. Read-only picking, display
controls and 3-D pinning change presentation without writing labels.

## Display controls

Adjust intensity range/contrast for the raw image, label opacity, region-mask
overlay, and layer visibility. Display changes help inspection but do not alter
source pixels or label values.

The labels panel lets you activate an instance, show or hide labels, and solo a
label in dense areas. The active ID is the target used by painting and several
other tools. **Select** (shortcut shown in the UI, default `V`) picks the label
under the cursor. **New** chooses an unused positive instance ID.

## Details of one or several mitochondria

Press **Details** on a label's row in the Labels list (**This layer** or
**All**), or right-click the row or the label on the image and choose
**Details**. A small panel opens beside the list with that mitochondrion's size,
length, widths and shape. To measure several at once, tick their boxes and press
**Measure selected**; Shift-click ticks a range. It works in
**View** and **Annotate** for signed-in users with access to the task. Public
links, hard-case share links and submission snapshots do not have it.

Opening Details does not change the active label, tool, layer or zoom, and never
saves or changes labels. If the right-hand panels were hidden, they are shown.
Close the panel with **✕** or **Escape**. While a menu is open, or a proposal or
box is in progress on the image, Escape cancels that first; press it again to
close Details.

The panel keeps a list of every mitochondrion you measure, which you can paste into
a spreadsheet. See
[Measure mitochondria in the viewer](09-measurements.md#measure-mitochondria-in-the-viewer)
for the values, what is saved and what is not, and copying.

## 3-D label inspection

The 3-D panel renders selected label surfaces for spatial context. Use it to
check continuity and relationships, but confirm fine boundaries in orthogonal
2-D planes. Surface smoothing and rendering are visual aids, not a new saved
segmentation.

## Loading and recovery

Large data may arrive as chunks or through a validated streaming pyramid.
Temporary empty tiles, a loading indicator, or a retryable error do not mean the
source was edited. If a problem persists, record the project, dataset, volume,
axis, layer, and whether the image, region, or label layer failed.

## Before editing

Confirm all of the following:

1. correct task and volume;
2. correct source or submission context;
3. axis and layer;
4. active label ID;
5. overwrite policy;
6. region-only state;
7. no unresolved Track preview.

[User guide](../user-guide.md) · Previous: [People and assignment](03-people-and-assignment.md) · Next: [Annotation tools](05-annotation-tools.md)
