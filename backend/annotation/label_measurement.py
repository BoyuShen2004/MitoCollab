"""Measure one saved label for the viewer's Details panel. Reads only.

The numbers come from ``measurements.measure_label_crop``, the function the
full run uses, on the file the Labels panel lists (``get_labels_summary``).
Nothing here creates, seeds or changes a label file.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from dataclasses import asdict, fields

from annotation import measurement_jobs
from annotation.measurement_spacing import measurement_spacing
from annotation.measurements import (
    SKIPPED_CROP_LIMIT,
    MeasurementError,
    MitoMeasurement,
    measure_label_crop,
    read_label_crop,
    validate_voxel_size,
)
from annotation.morphology import METHOD_VERSION
from annotation.visualization.slice_io import SliceIOError

logger = logging.getLogger(__name__)

# ``skipped_reason`` values only this endpoint reports, beside ``crop_limit``.
SKIPPED_NO_VOXEL_SIZE = "no_voxel_size"
SKIPPED_NO_VOXELS = "no_voxels"
REASONS = {
    SKIPPED_NO_VOXEL_SIZE: "This volume has no complete voxel size, so only the voxel count is known. "
                           "A manager can set the voxel size.",
    SKIPPED_NO_VOXELS: "This label has no voxels in the saved labels.",
    SKIPPED_CROP_LIMIT: "This label is too large to measure here. Only its volume and voxel count are available.",
}

# One measurement at a time in this process: the largest crop allowed takes
# seconds of CPU and hundreds of MB, and the same process serves everyone's slices.
BUSY_WAIT_SECONDS = 3.0
_slot = threading.Lock()

MAX_CACHED_ROWS = 256
_cache: OrderedDict[tuple, dict] = OrderedDict()
_cache_lock = threading.Lock()


class LabelMeasurementError(Exception):
    """A request that cannot be answered; ``status`` is the HTTP status."""

    def __init__(self, detail: str, status: int):
        super().__init__(detail)
        self.detail = detail
        self.status = status


def _changed() -> LabelMeasurementError:
    return LabelMeasurementError("The saved labels changed while this label was being measured. Try again.", 409)


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _cache_get(key):
    with _cache_lock:
        row = _cache.get(key)
        if row is not None:
            _cache.move_to_end(key)
        return row


def _cache_put(key, row) -> None:
    with _cache_lock:
        _cache[key] = row
        _cache.move_to_end(key)
        while len(_cache) > MAX_CACHED_ROWS:
            _cache.popitem(last=False)


def _voxel_size_nm(volume):
    """(z, y, x) in nm, or ``None`` when any axis is unknown."""
    values = measurement_spacing(volume)["voxel_size_um_zyx"]
    try:
        # Stored in um, measured in nm: the one conversion, as in measurement_input.
        return validate_voxel_size([v * 1000 if v is not None else None for v in values])
    except MeasurementError:
        return None


def _file_state(volume):
    """``(path, version, revision)`` of the label file the Labels panel reads.
    ``revision`` is the token the editor already gets with every plane and Save."""
    from annotation.services import _visible_label_path, _working_label_revision

    path = _visible_label_path(volume)
    if path is None:
        raise LabelMeasurementError("This volume has no saved labels yet.", 404)
    stat = path.stat()
    version = (str(path), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return path, version, _working_label_revision(path)


def _unmeasured_row(label_id, voxel_count, touches_edge, reason) -> dict:
    row = {field.name: None for field in fields(MitoMeasurement)}
    row.update(label_id=label_id, voxel_count=voxel_count, touches_edge=touches_edge, skipped_reason=reason)
    return row


def _find_label(volume, path, label_id):
    """``(voxel_count, box)`` of a saved label; ``(0, None)`` when the label is
    tracked but has no voxels. Unknown labels are a 404."""
    from annotation.cellable_port.labels_3d import label_summary
    from annotation.services import _load_label_metadata_store

    summary = label_summary(path)
    box = summary["bboxes"].get(label_id)
    if box is not None:
        return next(int(e["voxel_count"]) for e in summary["labels"] if int(e["id"]) == label_id), box
    store, _ = _load_label_metadata_store(volume)
    if store.get(label_id) is not None:
        return 0, None
    raise LabelMeasurementError(f"Label {label_id} is not in the saved labels of this volume.", 404)


def _measure(crop, voxel) -> dict:
    try:
        return asdict(measure_label_crop(crop, voxel))
    except ImportError as exc:
        logger.exception("The measurement library could not be loaded")
        raise LabelMeasurementError(
            "Measuring is not available on this server: a measurement library (kimimaro) could not be loaded. "
            "Ask the maintainer.", 503) from exc
    except OSError as exc:      # e.g. no usable temporary folder
        logger.exception("Label measurement could not use its temporary files")
        raise LabelMeasurementError(
            "The server could not measure this label because it could not use its temporary folder. "
            "Ask the maintainer.", 503) from exc
    except Exception as exc:
        logger.exception("Label %s could not be measured", crop.label_id)
        raise LabelMeasurementError("This label could not be measured. Ask the maintainer to check the server log.",
                                    500) from exc


def _measure_uncached(volume, label_id, voxel) -> tuple[dict, str]:
    from annotation.label_paths import working_label_rel_path
    from annotation.visualization.slice_io import open_label_volume_readonly, read_committed_labels, resolve_path

    # Saves wait only while the crop is copied, not while it is measured.
    with read_committed_labels(resolve_path(working_label_rel_path(volume))):
        path, version, revision = _file_state(volume)
        count, box = _find_label(volume, path, label_id)
        crop = None
        if box is not None:
            crop = read_label_crop(open_label_volume_readonly(path), label_id, count, box,
                                   max_crop_voxels=measurement_jobs.MAX_CROP_VOXELS if voxel else 0)
            if crop.mask is not None and int(crop.mask.sum()) != count:
                raise _changed()
        if _file_state(volume)[1] != version:
            raise _changed()

    if crop is None:
        row = _unmeasured_row(label_id, 0, None, SKIPPED_NO_VOXELS)
    elif voxel is None:
        row = _unmeasured_row(label_id, count, crop.touches_edge, SKIPPED_NO_VOXEL_SIZE)
    else:
        row = _measure(crop, voxel)

    volume.refresh_from_db()
    if _file_state(volume)[1] != version or _voxel_size_nm(volume) != voxel:
        raise _changed()
    _cache_put((version, label_id, voxel, METHOD_VERSION), row)
    return row, revision


def _row(volume, label_id, voxel) -> tuple[dict, str]:
    def cached():
        _, version, revision = _file_state(volume)
        row = _cache_get((version, label_id, voxel, METHOD_VERSION))
        return None if row is None else (row, revision)

    found = cached()
    if found:
        return found
    if not _slot.acquire(timeout=BUSY_WAIT_SECONDS):
        raise LabelMeasurementError("Another label is being measured right now. Try again in a moment.", 503)
    try:
        # The request just waited for may have measured this same label.
        return cached() or _measure_uncached(volume, label_id, voxel)
    finally:
        _slot.release()


def measure_saved_label(volume, label_id: int) -> dict:
    """The Details payload for one label. Raises ``LabelMeasurementError``."""
    voxel = _voxel_size_nm(volume)
    try:
        row, revision = _row(volume, label_id, voxel)
    except (SliceIOError, ValueError) as exc:
        raise LabelMeasurementError(str(exc), 400) from exc
    except OSError as exc:
        logger.exception("The saved labels of volume %s could not be read", volume.pk)
        raise LabelMeasurementError("The saved labels could not be read.", 400) from exc
    return {
        "row": dict(row),
        "reason": REASONS.get(row["skipped_reason"], ""),
        "voxel_size_nm_zyx": None if voxel is None else list(voxel),
        "method": METHOD_VERSION,
        "volume_id": volume.pk,
        "volume_name": volume.name,
        "revision": revision,
    }
