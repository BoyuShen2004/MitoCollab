"""Read-only access to the label snapshot a submission froze.

An in-app submit copies the working label into ``online-snapshot-<id>.tif``
(see :func:`annotation.services.submit_inapp_annotation`) and approval installs
exactly that file. Review therefore has to look at the snapshot too: the
annotator may keep painting after submitting, and a reviewer reading the
working copy would be judging a version other than the one their decision
installs.

The label *read* endpoints accept ``?submission=<id>``. With it they serve this
module's snapshot reads instead of the working copy; without it they behave
exactly as before. Writes never accept the parameter — see
:class:`SubmissionSnapshotWriteGuardMiddleware`.

Lifecycle state (Proposed/Edited/Verified) lives in a JSON sidecar beside the
*working* mask, not in the TIFF, so submit freezes a copy of it next to the
snapshot (:func:`freeze_lifecycle_state`). Submissions made before that existed,
and offline uploads, have no frozen copy; their summaries report the current
working state and say so with ``state_source: "current"``.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from django.http import JsonResponse

logger = logging.getLogger(__name__)

SNAPSHOT_PARAM = "submission"


class SnapshotUnavailable(Exception):
    """The requested snapshot cannot be served; carries the HTTP status."""

    def __init__(self, detail: str, status: int):
        super().__init__(detail)
        self.detail = detail
        self.status = status


# --- resolving a request to a snapshot --------------------------------------

def can_view_submission(user, submission) -> bool:
    """Who may look at a submitted snapshot.

    Mirrors ``SubmissionDetailView``: managers see every submission and an
    annotator sees their own. The task's current assignee is included too, so a
    reassigned task's annotator can still open the round they are asked to fix.
    """
    from accounts.roles import is_manager

    if is_manager(user):
        return True
    uid = getattr(user, "id", None)
    if uid is None:
        return False
    return submission.annotator_id == uid or submission.task.assigned_to_id == uid


def requested_submission(request, task):
    """The submission named by ``?submission=``, or ``None`` when absent.

    Raises :class:`SnapshotUnavailable` for a malformed id (400), a submission
    of a different task (404, indistinguishable from "no such submission" so
    ids of other tasks are not probeable), a viewer who may not see it (403),
    or a submission whose file is gone (404).
    """
    from .models import AnnotationSubmission

    raw = request.query_params.get(SNAPSHOT_PARAM)
    if raw is None or raw == "":
        return None
    try:
        submission_id = int(raw)
    except (TypeError, ValueError):
        raise SnapshotUnavailable("submission must be an integer id.", 400)
    submission = (
        AnnotationSubmission.objects.select_related("task")
        .filter(pk=submission_id, task_id=task.pk)
        .first()
    )
    if submission is None:
        raise SnapshotUnavailable("No such submission for this task.", 404)
    if not can_view_submission(request.user, submission):
        raise SnapshotUnavailable("You do not have access to this submission.", 403)
    if not submission.label_file:
        raise SnapshotUnavailable("This submission has no label snapshot.", 404)
    if not snapshot_path(submission).exists():
        raise SnapshotUnavailable("The submitted label file is missing from storage.", 404)
    return submission


def snapshot_path(submission) -> Path:
    from .visualization.slice_io import resolve_path

    return resolve_path(submission.label_file.name)


def snapshot_metadata_path(submission) -> Path:
    """Where submit froze the lifecycle sidecar for this snapshot."""
    path = snapshot_path(submission)
    return path.with_name(f"{path.stem}.lifecycle.json")


# --- freezing state at submit ------------------------------------------------

def freeze_lifecycle_state(submission) -> None:
    """Copy the working lifecycle sidecar beside the submission's snapshot.

    Best effort by design: a failure here leaves the snapshot readable with
    ``state_source: "current"``, which is honest, whereas failing the submit
    would lose a handover the annotator already made.
    """
    try:
        from .services import _load_label_metadata_store

        store, _path = _load_label_metadata_store(submission.task.volume)
        store.save(str(snapshot_metadata_path(submission)))
    except Exception:  # pragma: no cover - logged, never fatal
        logger.exception(
            "Could not freeze lifecycle state for submission %s", submission.pk
        )


def _lifecycle_store(submission):
    """``(store, state_source)`` — the frozen sidecar when one exists."""
    from .cellable_port.label_state import LabelMetadataStore
    from .services import _load_label_metadata_store

    store = LabelMetadataStore()
    frozen = snapshot_metadata_path(submission)
    if frozen.exists() and store.load(str(frozen)):
        return store, "submission"
    try:
        store, _path = _load_label_metadata_store(submission.task.volume)
    except ValueError:
        store = LabelMetadataStore()
    return store, "current"


# --- snapshot reads ------------------------------------------------------------

def _open_snapshot(submission):
    from .visualization.slice_io import _open_volume

    # ``_open_volume`` is LRU-cached by path+mtime, so repeated slice reads of
    # one snapshot reuse a single memmap instead of rereading the volume.
    return _open_volume(snapshot_path(submission))


def snapshot_label_slice_ids(submission, axis: str, index: int) -> dict:
    import numpy as np

    from .visualization.slice_io import AXES, encode_label_rle

    array = _open_snapshot(submission)
    axis_index = AXES[axis]
    n = int(array.shape[axis_index])
    idx = max(0, min(int(index), n - 1))
    if axis == "z":
        plane = np.asarray(array[idx])
    elif axis == "y":
        plane = np.asarray(array[:, idx, :])
    else:
        plane = np.asarray(array[:, :, idx])
    return {
        "shape": list(plane.shape),
        "runs": encode_label_rle(plane),
        # The snapshot never changes; a stable token keeps the client's
        # revision bookkeeping well-formed without implying a writable copy.
        "revision": f"submission:{submission.pk}",
    }


def snapshot_label_max_id(submission) -> int:
    from .visualization.slice_io import label_max_id

    return label_max_id(snapshot_path(submission), _open_snapshot(submission))


def snapshot_labels_summary(submission) -> dict:
    """Same shape as :func:`annotation.services.get_labels_summary`, over the
    snapshot, plus ``state_source``."""
    from .cellable_port.label_state import LabelState
    from .cellable_port.labels_3d import label_summary

    store, state_source = _lifecycle_store(submission)
    summary = label_summary(snapshot_path(submission))
    stats = {"total": 0, "proposed": 0, "edited": 0, "verified": 0}
    rows = []
    for row in summary["labels"]:
        meta = store.get(row["id"])
        state = meta.state.value if meta else LabelState.PROPOSED.value
        stats["total"] += 1
        stats[state] += 1
        rows.append(
            {
                **row,
                "state": state,
                "origin": meta.origin.value if meta else "unknown",
                "verified_at": meta.verified_at if meta else "",
                # Revert edits the working copy; never offered on a snapshot.
                "can_revert": False,
            }
        )
    rows.sort(key=lambda row: int(row["id"]))
    return {"labels": rows, "stats": stats, "state_source": state_source}


def snapshot_region_label_ids(submission) -> dict:
    from .region_mask import region_touching_label_ids
    from .visualization.slice_io import resolve_path

    volume = submission.task.volume
    if not volume.region_mask_location:
        return {"has_region": False, "ids": []}
    ids = region_touching_label_ids(
        snapshot_path(submission), resolve_path(volume.region_mask_location)
    )
    return {"has_region": True, "ids": sorted(ids)}


def snapshot_labels_3d_mesh(submission, label_ids: list[int], *, detail_ids=(), neighbors_of=None) -> dict:
    """``services.get_labels_3d_mesh`` for the submitted snapshot: the focus
    label's neighbours are ranked from the snapshot, not the working copy."""
    from .cellable_port.labels_3d import labels_3d_mesh, nearby_labels
    from .services import _render_voxel_size

    path = snapshot_path(submission)
    spacing = _render_voxel_size(submission.task.volume)
    neighbors = nearby_labels(path, neighbors_of, spacing) if neighbors_of is not None else []
    wanted = ([neighbors_of, *(k for k, _ in neighbors), *label_ids]
              if neighbors_of is not None else label_ids)
    result = labels_3d_mesh(path, wanted, detail_ids=detail_ids)
    result["neighbors"] = neighbors
    result["voxel_size"] = spacing
    return result


def snapshot_labels_3d_preview(submission, label_ids: list[int]) -> dict:
    from .cellable_port.labels_3d import labels_3d_preview

    return labels_3d_preview(snapshot_path(submission), label_ids)


# --- writes never take a snapshot --------------------------------------------

# Task routes that are reads despite POST: the 3D endpoints take their id list
# in the body only because it can be too long for a query string.
_TASK_ROUTE = re.compile(r"^/api/tasks/\d+/")
_READ_POSTS = re.compile(r"^/api/tasks/\d+/labels-3d(-mesh)?/$")
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


class SubmissionSnapshotWriteGuardMiddleware:
    """Refuse any task write that names a submission.

    A snapshot is immutable evidence of what was handed over. A write carrying
    ``?submission=`` is a client that believes it is editing that snapshot;
    silently applying it to the working copy instead would be exactly the
    confusion this feature exists to remove, so it is rejected before any view
    runs.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            request.method not in _SAFE_METHODS
            and SNAPSHOT_PARAM in request.GET
            and _TASK_ROUTE.match(request.path)
            and not _READ_POSTS.match(request.path)
        ):
            return JsonResponse(
                {
                    "detail": "Submitted snapshots are read-only. Open the "
                    "current working version to edit.",
                    "reason": "submission_snapshot_read_only",
                },
                status=400,
            )
        return self.get_response(request)
