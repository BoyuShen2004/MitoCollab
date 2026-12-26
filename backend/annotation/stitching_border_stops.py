"""Stitching phase 6b: mitochondria that stop at a tile border.

An object can end exactly on the face two tiles share, with nothing joined on
the other side (most often the other tile has no label there). Its volume, area
and length are then those of a cut piece, though no measurement says so. This
lists every such place in ``border_stops.csv``; ``stitch_deliver`` flags the
objects ``stops_at_tile_border``. Nothing is measured, and only the two facing
planes of each seam are read. The rule is in ``docs/engineering/stitching.md``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from annotation.stitching import (
    AXES,
    REGION_VOXELS,
    Inventory,
    StitchingError,
    _areas,
    _check_label_dtype,
    build_inventory,
    check_seams_csv,
    code_revision,
    face_plane,
    file_sha256,
    load_tile_ids,
    load_tiles_csv,
    open_tile,
    plane_contacts,
    read_csv,
    require_stitchable,
    write_csv,
)
from annotation.stitching_deliver import BORDER_STOPS, BORDER_STOPS_INPUTS, BORDER_STOPS_RUN, core_flags

BORDER_STOPS_FIELDS = ("object_id", "seam", "axis", "position", "tile", "label", "other_tile", "face_voxels",
                       "other_label_voxels")


@dataclass
class BorderStopsResult:
    rows: list[dict]
    counts: dict[str, int]


def plane_stops(plane: np.ndarray, other: np.ndarray, object_of, other_object_of,
                wanted) -> list[tuple[int, int, int, int]]:
    """``(object_id, label, face_voxels, other_label_voxels)`` for every label on ``plane`` that
    belongs to a ``wanted`` object and faces no voxel of the same object on ``other``.

    ``object_of`` and ``other_object_of`` give the object of a label of each tile: label IDs
    are per tile, so they are never compared with each other."""
    facing: dict[int, list[tuple[int, int]]] = {}
    for label, other_label, contact, _, _ in plane_contacts(plane, other):
        facing.setdefault(label, []).append((other_label, contact))
    stops = []
    for label, face_voxels in sorted(_areas(plane).items()):
        o = object_of(label)
        across = facing.get(label, [])
        if o in wanted and all(other_object_of(other_label) != o for other_label, _ in across):
            stops.append((o, label, face_voxels, sum(contact for _, contact in across)))
    return stops


def find_border_stops(inventory: Inventory, tile_ids: dict[str, dict], objects: dict[int, int],
                      wanted: set[int]) -> list[dict]:
    """The border_stops.csv rows, by seam, then tile A before tile B, then label."""
    by_name = {t.name: t for t in inventory.tiles}

    def object_lookup(tile: str):
        ids = tile_ids[tile]

        def object_of(label: int) -> int:
            o = objects.get(ids["id_offset"] + label) if label <= ids["max_local_id"] else None
            if o is None:
                raise StitchingError(f"{tile}: label {label} is not in objects.csv; rerun stitch_ids and the later "
                                     "phases")
            return o
        return object_of

    rows = []
    for seam in inventory.seams:
        planes, lookups = [], []
        for name, side in ((seam.tile_a, "a"), (seam.tile_b, "b")):
            tile = by_name[name]
            with open_tile(tile.path) as volume:
                _check_label_dtype(volume.dtype, name)
                planes.append(face_plane(volume, tile, seam, side=side))
            lookups.append(object_lookup(name))
        names = (seam.tile_a, seam.tile_b)
        for i, j in ((0, 1), (1, 0)):
            for o, label, face_voxels, other_voxels in plane_stops(planes[i], planes[j], lookups[i], lookups[j],
                                                                   wanted):
                rows.append({"object_id": o, "seam": seam.seam, "axis": AXES[seam.axis], "position": seam.position,
                             "tile": names[i], "label": label, "other_tile": names[j], "face_voxels": face_voxels,
                             "other_label_voxels": other_voxels})
    return rows


def run_border_stops(work) -> BorderStopsResult:
    work = Path(work)
    for name in BORDER_STOPS_INPUTS:
        if not (work / name).exists():
            raise StitchingError(f"{work / name} not found; run the earlier stitching phase first")
    # Hashed before anything is read: a file replaced during the run then no longer matches.
    sha256 = {name: file_sha256(work / name) for name in BORDER_STOPS_INPUTS}
    inventory = build_inventory(load_tiles_csv(work))
    require_stitchable(inventory)
    check_seams_csv(work, inventory)
    tile_ids = load_tile_ids(work, inventory.tiles)     # refuses when a tile file changed since stitch_ids
    objects = {int(r["global_id"]): int(r["object_id"]) for r in read_csv(work / "objects.csv")}
    measured = {int(r["object_id"]): r for r in read_csv(work / "measurements.csv")}
    if not measured.keys() <= set(objects.values()):
        raise StitchingError("measurements.csv holds objects that are not in objects.csv; rerun stitch_measure")

    rows = find_border_stops(inventory, tile_ids, objects, measured.keys())
    stopped = {r["object_id"] for r in rows}
    # Core in a delivery without this reason: it reaches into the region (when there is one) and no other
    # reason holds.
    core = [o for o in stopped if not any(core_flags(measured[o]).values())
            and int(measured[o].get(REGION_VOXELS, 1)) > 0]
    counts = {"seams": len(inventory.seams), "measured_objects": len(measured), "stops": len(rows),
              "objects": len(stopped), "otherwise_core_objects": len(core)}
    write_csv(work / BORDER_STOPS, BORDER_STOPS_FIELDS, rows)
    (work / BORDER_STOPS_RUN).write_text(json.dumps({
        "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "code_revision": code_revision(),
        "counts": counts, "sha256": sha256}, indent=2) + "\n")
    return BorderStopsResult(rows, counts)
