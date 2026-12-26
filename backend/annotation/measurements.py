"""Per-instance size, length and morphology measurements for a label volume.

The skeleton is the TEASAR (kimimaro) skeleton, voxel size applied once, in
the array's (Z, Y, X) axis order. ``measure_label_volume`` measures each label
with ``morphology.measure_morphology``, exactly as ``volume_measure`` does, so
the website reports the same numbers as ``measure_volume`` and the stitching
deliveries:

- ``length_um`` is the corrected length (``Morphology.length_smoothed_nm``):
  the skeleton smoothed along each branch, its ends carried to the object's
  tip, short unbranched objects measured along their centre curve.
- ``length_raw_um`` is the raw cable length (sum of skeleton edge lengths),
  kept for comparison; it reads about a third long on (30, 8, 8) nm data.
- ``skeleton_length_um`` is the same raw value, kept under its old name for
  readers of earlier results.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from annotation.cellable_port.labels_3d import label_summary
from annotation.third_party.em_erl_skel import skel_to_length, vol_to_skel
from annotation.visualization.slice_io import open_label_volume_readonly

CROP_PAD = 2
DUST_SIZE = 100
SKIPPED_CROP_LIMIT = "crop_limit"


class MeasurementError(ValueError):
    """Raised when a volume cannot be measured (missing file, bad voxel size)."""


@dataclass(frozen=True)
class MitoMeasurement:
    """One label's measurements. ``None`` means not available: the label was
    skipped (``skipped_reason``), has no skeleton (below the dust size), or the
    value is undefined for its skeleton (e.g. no path with two ends). Never 0
    in place of a missing value, except ``skeleton_length_um`` (below).

    - ``skeleton_length_um``: the **raw** TEASAR cable length, under the name
      results have always used. 0.0 without a skeleton, ``None`` when skipped,
      as before. New readers should use ``length_um`` / ``length_raw_um``.
    - ``length_um``: the corrected length (``Morphology.length_smoothed_nm``),
      as the delivery CSV's ``length_um``.
    - ``length_raw_um``: the raw cable length, as the delivery's
      ``length_raw_um``; ``None`` (not 0) without a skeleton.
    - ``longest_path_um`` / ``longest_path_raw_um``: the main path's corrected
      and raw length, as the delivery's columns of the same names.
    - The rest are ``Morphology``'s features in the delivery's units: widths in
      nm, lengths in um, surface area in um^2. ``surface_area_um2`` and
      ``sphericity`` come from the mask, so an object below the dust size has
      them even though it has no skeleton.
    - ``voxel_count``, ``volume_um3`` and ``touches_edge`` are of the whole label.
      Everything from the skeleton and the surface (all lengths, ``skeleton_length_um``
      included) is of its largest connected piece. ``n_pieces`` counts the pieces,
      ``outside_largest_frac`` is the share of voxels outside the largest, and
      ``fragmented`` is true when that share is 5 % or more.
    """
    label_id: int
    voxel_count: int
    volume_um3: float
    skeleton_length_um: float | None
    touches_edge: bool = False
    skipped_reason: str | None = None
    length_um: float | None = None
    length_raw_um: float | None = None
    length_method: str | None = None
    short_object: bool | None = None
    width_mean_nm: float | None = None
    width_median_nm: float | None = None
    width_min_nm: float | None = None
    width_max_nm: float | None = None
    branch_points: int | None = None
    endpoints: int | None = None
    longest_path_um: float | None = None
    longest_path_raw_um: float | None = None
    end_to_end_um: float | None = None
    tortuosity: float | None = None
    surface_area_um2: float | None = None
    sphericity: float | None = None
    n_pieces: int | None = None
    outside_largest_frac: float | None = None
    fragmented: bool | None = None


# CSV columns of a ``MitoMeasurement`` (``measure_mito`` and the browser export), in the order of
# the delivery's ``mitochondria.csv``: the corrected length early, the morphology columns in
# ``stitching_deliver.DELIVERED_MORPHOLOGY`` order, the raw lengths last.
CSV_FIELDS = ("label_id", "voxel_count", "volume_um3", "length_um", "touches_edge", "skipped_reason",
              "width_mean_nm", "width_median_nm", "width_min_nm", "width_max_nm", "branch_points", "endpoints",
              "longest_path_um", "end_to_end_um", "tortuosity", "surface_area_um2", "sphericity",
              "short_object", "length_method", "n_pieces", "outside_largest_frac", "fragmented",
              "length_raw_um", "longest_path_raw_um")


def _scaled(value, scale):
    return None if value is None else value / scale


def morphology_fields(morphology) -> dict:
    """The ``MitoMeasurement`` fields for a ``morphology.Morphology``.

    ``Morphology`` reports ``length_nm`` and ``length_smoothed_nm`` as 0.0 when
    there is no skeleton; here they are ``None``. A skeleton exists exactly
    when ``length_method`` is set (``measure_morphology`` sets it then)."""
    has_skeleton = morphology.length_method is not None
    return {
        "skeleton_length_um": morphology.length_nm / 1000.0,
        "length_um": morphology.length_smoothed_nm / 1000.0 if has_skeleton else None,
        "length_raw_um": morphology.length_nm / 1000.0 if has_skeleton else None,
        "length_method": morphology.length_method,
        "short_object": morphology.short_object,
        "width_mean_nm": morphology.width_mean_nm, "width_median_nm": morphology.width_median_nm,
        "width_min_nm": morphology.width_min_nm, "width_max_nm": morphology.width_max_nm,
        "branch_points": morphology.branch_points, "endpoints": morphology.endpoints,
        "longest_path_um": _scaled(morphology.longest_path_smoothed_nm, 1e3),
        "longest_path_raw_um": _scaled(morphology.longest_path_nm, 1e3),
        "end_to_end_um": _scaled(morphology.end_to_end_nm, 1e3),
        "tortuosity": morphology.tortuosity,
        "surface_area_um2": _scaled(morphology.surface_area_nm2, 1e6),
        "sphericity": morphology.sphericity,
        "n_pieces": morphology.pieces, "outside_largest_frac": morphology.outside_largest_frac,
        "fragmented": morphology.fragmented,
    }


def validate_voxel_size(voxel_size_zyx) -> tuple[float, float, float]:
    if voxel_size_zyx is None or len(voxel_size_zyx) != 3:
        raise MeasurementError("voxel size must be three values (z, y, x) in nm")
    if any(v is None for v in voxel_size_zyx):
        raise MeasurementError(f"voxel size is not fully set: (z, y, x) = {tuple(voxel_size_zyx)}")
    values = tuple(float(v) for v in voxel_size_zyx)
    if not all(math.isfinite(v) and v > 0 for v in values):
        raise MeasurementError(f"voxel size must be positive: (z, y, x) = {values}")
    return values


# TEASAR ``const`` (nm) of the lab's parameters. A side arm is skeletonised only when it is
# longer, from the main axis to its tip, than about this plus one tube radius.
TEASAR_CONST_NM = 500.0

# Voxels of background put round a mask that touches a face of its array before it is
# skeletonised (see ``skeletonize_mask``). One is enough to take the object off the face.
BORDER_PAD = 1


def validate_teasar_const(value) -> float:
    try:
        const = float(value)
    except (TypeError, ValueError):
        raise MeasurementError("TEASAR const must be a number of nm") from None
    if not math.isfinite(const) or const <= 0:
        raise MeasurementError("TEASAR const must be a positive number of nm")
    return const


def touches_array_face(mask: np.ndarray) -> bool:
    """Whether a 3D boolean mask has a voxel on any of the six faces of its array."""
    return any(bool(np.take(mask, index, axis=axis).any()) for axis in range(3) for index in (0, -1))


def skeletonize_mask(mask: np.ndarray, voxel_size_zyx, *, dust_size: int = DUST_SIZE,
                     teasar_const_nm: float = TEASAR_CONST_NM):
    """The TEASAR skeleton of a binary (Z, Y, X) mask, vertices in nm, or
    ``None`` when there is none (empty mask, or below the dust size).
    ``teasar_const_nm`` is the lab's 500 nm unless a run asks otherwise.

    A mask that touches a face of its array is an object cut off where the data
    stops (crops are padded everywhere else). kimimaro treats array faces as the
    borders of a chunk to be joined to its neighbour: it roots the skeleton at
    the contact on the face and traces a second contact first (``fix_borders``,
    which the lab's wrapper turns on). With the 500 nm invalidation that leaves
    much of a cut-off object without a path: a root in the middle of a body
    lying against the face covers one half of it, and two contacts 100 nm apart
    give a 200 nm skeleton for an 800 nm object. Such a mask is therefore
    skeletonised inside ``BORDER_PAD`` voxels of background, so it touches no
    face and is treated like any other object; the vertices are moved back.
    The TEASAR parameters are the lab's, unchanged. A mask that touches no
    face is passed as it is and gives exactly the skeleton it always did."""
    res = validate_voxel_size(voxel_size_zyx)
    const = validate_teasar_const(teasar_const_nm)
    labels = (np.asarray(mask) > 0).astype(np.uint8)
    pad = BORDER_PAD if labels.ndim == 3 and labels.size and touches_array_face(labels) else 0
    if pad:
        labels = np.pad(labels, pad)
    skels = vol_to_skel(labels, obj_ids=[1], res=res, dust_size=dust_size, progress=False, const=const)
    if not skels:
        return None
    skeleton = skels[1]
    if pad:
        vertices = np.asarray(skeleton.vertices)
        skeleton.vertices = vertices - (pad * np.asarray(res, vertices.dtype))
    return skeleton


def skeleton_length_nm(mask: np.ndarray, voxel_size_zyx, *, dust_size: int = DUST_SIZE) -> float:
    """Cable length in nm of the skeleton of a binary (Z, Y, X) mask."""
    skeleton = skeletonize_mask(mask, voxel_size_zyx, dust_size=dust_size)
    if skeleton is None:
        return 0.0
    rows = skel_to_length({1: skeleton}, res=[1, 1, 1])
    return float(rows[0, 1])


@dataclass(frozen=True)
class LabelCrop:
    """One label cut out of its volume: all that measuring it needs, detached
    from the file. ``box`` and ``window`` are ``(z1, z2, y1, y2, x1, x2)`` in
    volume voxels, upper bounds exclusive; ``mask`` is the label inside
    ``window``, or ``None`` when that window exceeds the crop limit."""
    label_id: int
    voxel_count: int
    box: tuple[int, ...]
    window: tuple[int, ...]
    volume_box: tuple[int, ...]
    mask: np.ndarray | None

    @property
    def touches_edge(self) -> bool:
        return any(a == b for a, b in zip(self.box, self.volume_box))


def read_label_crop(volume, label_id: int, voxel_count: int, box, *, max_crop_voxels: int | None = None) -> LabelCrop:
    """Read one label's padded crop from a (Z, Y, X) ``volume``. ``box`` and
    ``voxel_count`` come from ``label_summary``."""
    shape = volume.shape
    volume_box = tuple(v for n in shape for v in (0, n))
    bounds = [(max(0, box[2 * i] - CROP_PAD), min(n, box[2 * i + 1] + CROP_PAD)) for i, n in enumerate(shape)]
    mask = None
    if max_crop_voxels is None or math.prod(b - a for a, b in bounds) <= max_crop_voxels:
        mask = np.asarray(volume[tuple(slice(a, b) for a, b in bounds)]) == label_id
    return LabelCrop(label_id, voxel_count, tuple(box), tuple(v for bound in bounds for v in bound), volume_box, mask)


def measure_label_crop(crop: LabelCrop, voxel_size_zyx, *, dust_size: int = DUST_SIZE) -> MitoMeasurement:
    """Measure one label. The full run and the viewer's single-label endpoint
    both come through here, so they report the same numbers.

    The crop goes through ``morphology.measure_morphology`` with the array
    faces the label touches as ``cut_boxes``, as ``volume_measure.measure_label``
    does: an end cut off by the edge of the data is not carried to a tip it
    does not have. A label over the crop limit (no mask) keeps its volume and
    is reported with ``skipped_reason`` and no length or morphology."""
    # Imported here: morphology and volume_measure import this module.
    from annotation.morphology import measure_morphology
    from annotation.volume_measure import outer_face_layers

    voxel = validate_voxel_size(voxel_size_zyx)
    whole_label = {
        "label_id": crop.label_id, "voxel_count": crop.voxel_count,
        "volume_um3": crop.voxel_count * (voxel[0] * voxel[1] * voxel[2]) / 1e9,
        "touches_edge": crop.touches_edge,
    }
    if crop.mask is None:
        return MitoMeasurement(**whole_label, skeleton_length_um=None, skipped_reason=SKIPPED_CROP_LIMIT)
    morphology = measure_morphology(crop.mask, voxel, dust_size=dust_size,
                                    cut_boxes=outer_face_layers(crop.box, crop.volume_box, crop.window))
    return MitoMeasurement(**whole_label, **morphology_fields(morphology))


def measure_label_volume(path, voxel_size_zyx, *, dust_size: int = DUST_SIZE, max_crop_voxels: int | None = None) -> list[MitoMeasurement]:
    """Measure every nonzero instance in the label volume at ``path``, one
    ``measure_label_crop`` per label.

    Labels whose padded crop exceeds ``max_crop_voxels`` are reported with
    ``skipped_reason`` set and no length or morphology, instead of failing the
    run.
    """
    path = Path(path)
    if not path.exists():
        raise MeasurementError(f"label file not found: {path}")
    voxel = validate_voxel_size(voxel_size_zyx)

    summary = label_summary(path)
    volume = open_label_volume_readonly(path)
    results = []
    for entry in summary["labels"]:
        lid = int(entry["id"])
        if lid == 0:
            continue
        crop = read_label_crop(volume, lid, int(entry["voxel_count"]), summary["bboxes"][lid],
                               max_crop_voxels=max_crop_voxels)
        results.append(measure_label_crop(crop, voxel, dust_size=dust_size))
    return results
