"""Persist one bounded group of pending editor planes under a single volume lock."""
import os
import time

import numpy as np

from . import label_batch_journal as journal
from . import services
from .cellable_port import labels_3d
from .region_mask import protect_slice_outside_roi
from .visualization import slice_io

MAX_PLANES = 64
MAX_PIXELS = 32 * 1024 * 1024


def _decode(runs, shape, dtype):
    pairs = np.asarray(runs)
    if pairs.ndim != 2 or pairs.shape[1] != 2 or pairs.dtype.kind not in "iu":
        raise ValueError("Expected integer [label, length] pairs.")
    ids, lengths = pairs.T
    pixels = int(np.prod(shape))
    if (len(pairs) > pixels or np.any(ids < 0) or np.any(ids > np.iinfo(dtype).max)
            or np.any(lengths < 1) or np.any(lengths > pixels) or int(lengths.sum()) != pixels):
        raise ValueError("Invalid label id or run length for this mask.")
    return np.repeat(ids.astype(dtype), lengths.astype(np.intp)).reshape(shape)


def _absent_labels(mm, candidates):
    """Check all unresolved IDs in one bounded pass, stopping once all are found."""
    missing = set(candidates)
    for z in range(0, len(mm), 8):
        if not missing:
            break
        slab = mm[z:z + 8]
        if len(missing) <= 3:
            missing -= {label for label in missing if np.any(slab == label)}
        else:
            missing.difference_update(np.unique(slab))
    return missing


@services._serialized_volume_write
def set_label_slice_batch(volume, axis, shape, slices, *, origin, expected_revision):
    if axis not in slice_io.AXES or not isinstance(slices, list) or not 1 <= len(slices) <= MAX_PLANES:
        raise ValueError("Invalid axis or number of planes for a batch save.")
    if not expected_revision or origin not in ("manual", "ai"):
        raise ValueError("Batch saves require a working revision and a valid origin.")
    image = slice_io._open_volume(slice_io.resolve_path(volume.image_location))
    dim = slice_io.AXES[axis]
    plane_shape = tuple(n for i, n in enumerate(image.shape) if i != dim)
    if tuple(shape) != plane_shape or len(slices) * int(np.prod(plane_shape)) > MAX_PIXELS:
        raise ValueError("Incorrect plane shape or batch exceeds the decoded pixel limit.")
    mm, owned_rel = services._writable_label(volume, image.shape)
    path = slice_io.resolve_path(owned_rel)
    if expected_revision != services._working_label_revision(path):
        raise services.LabelWriteConflict("The working mask changed. Reload before saving.")
    store, meta_path = services._load_label_metadata_store(volume)
    protected = store.verified_ids()
    seen, touched, present = set(), set(), set()
    originals, updates = {}, {}
    for plane in slices:
        if not isinstance(plane, dict):
            raise ValueError("Expected an indexed plane.")
        idx = plane.get("index")
        if type(idx) is not int or not 0 <= idx < mm.shape[dim] or idx in seen:
            raise ValueError("Invalid or duplicate plane index.")
        seen.add(idx)
        roi = plane.get("roi_only", False)
        if not isinstance(roi, bool):
            raise ValueError("roi_only must be a boolean.")
        # Which tool made the brand-new ids on this plane (see
        # services.parse_new_label_origins); malformed input is a 400.
        new_label_origins = services.parse_new_label_origins(plane.get("new_label_origins"))
        before = services._read_axis_slice(mm, axis, idx)
        after = _decode(plane.get("runs"), plane_shape, mm.dtype)
        if roi:
            after = protect_slice_outside_roi(volume, axis, idx, before, after)
        changed = before != after
        if not changed.any():
            continue
        try:
            services._assert_verified_labels_unchanged(volume, before, after, protected=protected)
        except services.VerifiedLabelConflict as exc:
            exc.index = idx
            raise
        labels = (set(np.unique(before[changed]).tolist()) | set(np.unique(after[changed]).tolist())) - {0}
        services._record_edited_labels(
            store, labels, origin, axis, idx, after,
            old_sl=before, new_label_origins=new_label_origins,
        )
        touched.update(labels)
        present.update(np.unique(after).tolist())
        originals[idx], updates[idx] = before, after

    if updates:
        previous_mtime = path.stat().st_mtime_ns
        journal.prepare(path, dim, originals)
        try:
            for index, after in updates.items():
                services._write_axis_slice(mm, axis, index, after)
            mm.flush()
            stat = path.stat()
            if stat.st_mtime_ns <= previous_mtime:
                os.utime(path, ns=(stat.st_atime_ns, max(time.time_ns(), previous_mtime + 1)))
            for label in _absent_labels(mm, touched - present):
                store.remove(label)
            services._save_label_metadata_store(store, meta_path)
            journal.sync_metadata(path)
        except Exception:
            journal.recover(path)
            raise
        journal.finish(path)
        slice_io.invalidate_read_caches(path)
        if axis == "z":
            labels_3d.update_summary_for_slices(path, updates.items(), mtime_ns_before=previous_mtime)
        else:
            labels_3d.forget_summary(path)
    max_id = slice_io.bump_label_max_id(path, mm, max(present, default=0))
    return {"max_label_id": max_id, "next_label_id": max_id + 1,
            "revision": services._working_label_revision(path), "changed_label_ids": sorted(touched)}
