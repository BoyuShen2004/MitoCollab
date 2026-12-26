"""``stitch_border_stops`` on synthetic tiles: which labels count as stopping at a tile border.

Every expected row was worked out by hand from the boxes. The delivery side (columns, core,
refusal of stale files) is in ``test_stitching.DeliverTests``.
"""

import hashlib
import json
import os
from pathlib import Path

import numpy as np
from django.core.management import CommandError
from django.test import SimpleTestCase

from annotation import stitching
from annotation.stitching_border_stops import BORDER_STOPS_FIELDS, plane_stops
from annotation.test_stitching import (
    T0,
    T1,
    T2,
    T4,
    T6,
    T7,
    StitchedGridMixin,
    TempDirMixin,
    read_rows,
    write_decisions,
    write_tiles,
)

VOXEL_ARGS = ("--voxel-size-zyx", "30", "8", "8")
COLUMNS = ("object_id", "seam", "axis", "position", "tile", "label", "other_tile", "face_voxels",
           "other_label_voxels")


class PlaneStopsTests(SimpleTestCase):
    def test_footprints(self):
        #         1: nothing across   2: meets 5 (same object) on one voxel only
        #         3: meets 7 (another object) on two of its three voxels
        plane = np.array([[1, 1, 0, 2, 2, 2, 0, 3, 3, 3]], np.uint16)
        other = np.array([[0, 0, 9, 0, 0, 5, 0, 7, 7, 0]], np.uint32)
        objects, others = {1: 10, 2: 20, 3: 30}, {5: 20, 7: 3, 9: 10}
        self.assertEqual(plane_stops(plane, other, objects.get, others.get, {10, 20, 30}),
                         [(10, 1, 2, 0), (30, 3, 3, 2)])
        self.assertEqual(plane_stops(plane, other, objects.get, others.get, {30}), [(30, 3, 3, 2)])

    def test_labels_of_one_object_are_judged_one_by_one(self):
        plane = np.array([[1, 1, 0, 2, 2]], np.uint16)
        other = np.array([[4, 6, 0, 0, 0]], np.uint16)
        # 1 meets 4 of its own object next to 6 of another one; 2, of the same object, meets nothing.
        self.assertEqual(plane_stops(plane, other, {1: 10, 2: 10}.get, {4: 10, 6: 11}.get, {10}), [(10, 2, 2, 0)])

    def test_the_same_label_id_is_not_the_same_object(self):
        plane = np.full((1, 3), 1, np.uint16)
        self.assertEqual(plane_stops(plane, plane, {1: 10}.get, {1: 11}.get, {10, 11}), [(10, 1, 3, 3)])
        self.assertEqual(plane_stops(plane, plane, {1: 10}.get, {1: 10}.get, {10}), [])


class GridBorderStopsTests(StitchedGridMixin, SimpleTestCase):
    """The shared 2 x 2 x 2 grid: stops on both sides, on all three axes."""

    def run_all(self, decisions):
        path = write_decisions(self.work / "border.csv", read_rows(self.work / "candidates.csv"), decisions)
        self.call("stitch_objects", "--work", str(self.work), "--decisions", str(path))
        self.call("stitch_measure", "--work", str(self.work), *VOXEL_ARGS)
        return self.call("stitch_border_stops", "--work", str(self.work))

    def rows(self):
        return [tuple(r.values()) for r in read_rows(self.work / "border_stops.csv")]

    def test_nothing_joined(self):
        self.run_all({})
        text = [tuple(map(str, r)) for r in (
            # A, Z seam, both sides
            (1, 0, "z", 8, T0, 1, T4, 16, 16), (8, 0, "z", 8, T4, 1, T0, 16, 16),
            # B, Y seam, shifted by 2 voxels: half of each footprint has a label across it
            (2, 1, "y", 32, T0, 2, T2, 12, 6), (5, 1, "y", 32, T2, 1, T0, 12, 6),
            # C, X seam, then Z seam
            (3, 2, "x", 32, T0, 3, T1, 12, 12), (4, 2, "x", 32, T1, 1, T0, 12, 12),
            (4, 3, "z", 8, T1, 1, "8-16_0-32_32-64_im", 16, 16),
            (70008, 3, "z", 8, "8-16_0-32_32-64_im", 70000, T1, 16, 16),
            # G against H1 and H2; H2 reaches 2 voxels past G
            (6, 5, "z", 8, T2, 2, T6, 64, 64), (70009, 5, "z", 8, T6, 1, T2, 40, 40),
            (70010, 5, "z", 8, T6, 2, T2, 40, 24),
            # F faces no label: E ends one voxel before the seam and is no stop
            (70012, 11, "x", 32, T7, 1, T6, 12, 0),
        )]
        self.assertEqual(self.rows(), text)
        self.assertEqual(tuple(read_rows(self.work / "border_stops.csv")[0]), COLUMNS)
        self.assertEqual(BORDER_STOPS_FIELDS, COLUMNS)

    def test_joined_objects_do_not_stop(self):
        err = self.run_all({0: "yes", 1: "yes", 2: "yes", 3: "yes", 4: "yes", 5: "yes"})
        self.assertEqual(self.rows(), [("70012", "11", "x", "32", T7, "1", T6, "12", "0")])
        self.assertIn("1 stop(s) at tile borders, 1 object(s), 1 of them otherwise core", err)

    def test_partly_joined(self):
        # G and H1 joined: G faces H1, so it does not stop; H2, answered no, does.
        self.run_all({0: "yes", 1: "yes", 2: "yes", 3: "yes", 4: "yes", 5: "no"})
        self.assertEqual([r[0] for r in self.rows()], ["70010", "70012"])

    def test_run_file_and_nothing_else_changes(self):
        path = write_decisions(self.work / "border.csv", read_rows(self.work / "candidates.csv"), {})
        self.call("stitch_objects", "--work", str(self.work), "--decisions", str(path))
        self.call("stitch_measure", "--work", str(self.work), *VOXEL_ARGS)
        before = {p.name: p.read_bytes() for p in self.work.iterdir() if p.is_file()}
        tiles = [t.path for t in stitching.load_tiles_csv(self.work)]
        tile_bytes = [Path(t).read_bytes() for t in tiles]
        self.call("stitch_border_stops", "--work", str(self.work))
        after = {p.name: p.read_bytes() for p in self.work.iterdir() if p.is_file()}
        self.assertEqual({n: b for n, b in after.items() if n in before}, before)
        self.assertEqual(set(after) - set(before), {"border_stops.csv", "border_stops_run.json"})
        self.assertEqual([Path(t).read_bytes() for t in tiles], tile_bytes)
        run = json.loads(after["border_stops_run.json"])
        self.assertEqual(set(run), {"finished_at", "code_revision", "counts", "sha256"})
        self.assertEqual(run["sha256"], {n: hashlib.sha256(before[n]).hexdigest()
                                         for n in ("measurements.csv", "objects.csv", "tile_ids.csv")})
        measured = {r["object_id"]: r for r in read_rows(self.work / "measurements.csv")}
        stopped = {r[0] for r in self.rows()}
        core = [o for o in stopped if measured[o]["touches_edge"] == "false"
                and measured[o]["unresolved_contacts"] == "0"]
        self.assertEqual(run["counts"], {"seams": 12, "measured_objects": 13, "stops": 12, "objects": 11,
                                         "otherwise_core_objects": len(core)})

    def test_refusals(self):
        with self.assertRaisesMessage(CommandError, "measurements.csv not found"):
            self.call("stitch_border_stops", "--work", str(self.make_dir()))
        self.run_all({})
        tile = stitching.load_tiles_csv(self.work)[0]
        os.utime(tile.path, ns=(1, 1))
        with self.assertRaisesMessage(CommandError, "changed since stitch_ids; rerun stitch_ids"):
            self.call("stitch_border_stops", "--work", str(self.work))


# A long tile below two short ones, so each seam covers half of its face; P lies across the join.
LONG, LEFT, RIGHT = "0-8_0-32_0-64_p", "8-16_0-32_0-32_p", "8-16_0-32_32-64_p"
PARTIAL_OBJECTS = (
    ("P", (2, 8, 4, 8, 30, 36), {LONG: 1}),
    ("P_right", (8, 12, 4, 8, 32, 36), {RIGHT: 1}),
    ("one_voxel", (7, 8, 20, 21, 50, 51), {LONG: 2}),
    ("inside", (2, 6, 20, 24, 4, 10), {LONG: 3}),
)


class PartialSeamTests(TempDirMixin, SimpleTestCase):
    def run_all(self, objects, decisions):
        tiles, work = self.make_dir(), self.make_dir() / "work"
        write_tiles(tiles, (LONG, LEFT, RIGHT), objects)
        self.call("stitch_inventory", "--tiles", str(tiles), "--work", str(work))
        self.call("stitch_ids", "--work", str(work))
        self.call("stitch_candidates", "--work", str(work))
        path = write_decisions(work / "d.csv", read_rows(work / "candidates.csv"), decisions)
        self.call("stitch_objects", "--work", str(work), "--decisions", str(path))
        self.call("stitch_measure", "--work", str(work), *VOXEL_ARGS)
        return work, self.call("stitch_border_stops", "--work", str(work))

    def test_each_seam_counts_its_own_part_of_the_face(self):
        work, err = self.run_all(PARTIAL_OBJECTS, {0: "yes"})
        # P is joined across the seam with RIGHT but its 2 x 4 voxels over LEFT face nothing, nor
        # does its part in RIGHT towards LEFT. One voxel on a face is enough.
        self.assertEqual([tuple(r.values()) for r in read_rows(work / "border_stops.csv")], [
            ("1", "0", "z", "8", LONG, "1", LEFT, "8", "0"),
            ("2", "1", "z", "8", LONG, "2", RIGHT, "1", "0"),
            ("1", "2", "x", "32", RIGHT, "1", LEFT, "16", "0"),
        ])
        # P reaches y 4-8 and z 2-12, clear of every outer face, and so does the single voxel.
        self.assertIn("3 stop(s) at tile borders, 2 object(s), 2 of them otherwise core", err)

    def test_header_without_stops(self):
        work, err = self.run_all(PARTIAL_OBJECTS[3:], {})
        self.assertEqual((work / "border_stops.csv").read_text().splitlines(), [",".join(COLUMNS)])
        self.assertIn("0 stop(s) at tile borders, 0 object(s), 0 of them", err)
