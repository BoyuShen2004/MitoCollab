"""Morphology features on synthetic shapes with known answers.

Shapes are analytic solids sampled on anisotropic (30, 8, 8) nm voxels, placed
off the voxel grid on purpose. The stitched-tile and ``measure_volume`` paths
are checked against ``measure_morphology`` on the same object in one unsplit
array. No data is committed.
"""

import json
import math
import shutil
import tempfile
from pathlib import Path
from unittest import skipUnless

import numpy as np
import scipy.ndimage as ndi
from django.core.management import CommandError
from django.test import SimpleTestCase
from scipy.spatial import cKDTree

from annotation import stitching_deliver, stitching_measure
from annotation.measurements import CROP_PAD, skeleton_length_nm, skeletonize_mask
from annotation.morphology import (
    METHOD_VERSION,
    MORPHOLOGY_FIELDS,
    Morphology,
    cap_ends,
    longest_path_nm,
    measure_morphology,
    skeleton_branches,
    smooth_path,
    smooth_skeleton,
    smoothed_cable_length_nm,
    skeleton_radii_nm,
    sphericity,
    surface_area_nm2,
    surface_mesh,
    width_stats_nm,
)
from annotation.test_stitching import StitchRunMixin, decide_all, read_rows, write_tiles
from annotation.test_volume_measure import write_precomputed
from annotation.visualization import slice_io

try:
    import tensorstore as ts
except ImportError:  # pragma: no cover - environment problem
    ts = None

VOXEL = (30.0, 8.0, 8.0)     # (Z, Y, X) nm
RADIUS, LENGTH = 120.0, 1600.0
# The 22 mitochondria.csv columns of the deliveries made before morphology.
ORIGINAL_MITO_FIELDS = (
    "mito_id", "volume_um3", "length_um", "volume_in_region_um3", "frac_in_region", "n_tiles", "tiles",
    "cut_off_at_data_edge", "crosses_region_boundary", "touches_unproofread_tile", "length_status",
    "bbox_z0", "bbox_z1", "bbox_y0", "bbox_y1", "bbox_x0", "bbox_x1", "center_z_nm", "center_y_nm", "center_x_nm",
    "core", "not_core_reasons")


def grid_nm(shape):
    """Voxel-centre coordinates (nm) of a (Z, Y, X) array, as open grids."""
    z, y, x = np.ogrid[:shape[0], :shape[1], :shape[2]]
    return z * VOXEL[0], y * VOXEL[1], x * VOXEL[2]


def cylinder_x(radius=RADIUS, length=LENGTH, offset=(7.0, 2.0), pad=4):
    """A flat-ended cylinder along X, its axis ``offset`` nm off the grid centre."""
    shape = (int(2 * radius / VOXEL[0]) + 2 * pad, int(2 * radius / VOXEL[1]) + 2 * pad,
             int(length / VOXEL[2]) + 2 * pad)
    z, y, x = grid_nm(shape)
    cz, cy = (shape[0] - 1) / 2 * VOXEL[0] + offset[0], (shape[1] - 1) / 2 * VOXEL[1] + offset[1]
    return ((z - cz) ** 2 + (y - cy) ** 2 <= radius ** 2) & (x >= pad * VOXEL[2]) & (x < pad * VOXEL[2] + length)


def capsule_x(radius=RADIUS, length=LENGTH, offset=(7.0, 2.0), pad=4):
    """A cylinder along X with hemispherical ends (``length`` is the straight part)."""
    shape = (int(2 * radius / VOXEL[0]) + 2 * pad, int(2 * radius / VOXEL[1]) + 2 * pad,
             int((length + 2 * radius) / VOXEL[2]) + 2 * pad)
    z, y, x = grid_nm(shape)
    cz, cy = (shape[0] - 1) / 2 * VOXEL[0] + offset[0], (shape[1] - 1) / 2 * VOXEL[1] + offset[1]
    start = pad * VOXEL[2] + radius
    return (z - cz) ** 2 + (y - cy) ** 2 + (x - np.clip(x, start, start + length)) ** 2 <= radius ** 2


def cylinder_z(radius=RADIUS, length=1500.0, offset=(3.0, 2.0), pad=4):
    shape = (int(length / VOXEL[0]) + 2 * pad, int(2 * radius / VOXEL[1]) + 2 * pad,
             int(2 * radius / VOXEL[2]) + 2 * pad)
    z, y, x = grid_nm(shape)
    cy, cx = (shape[1] - 1) / 2 * VOXEL[1] + offset[0], (shape[2] - 1) / 2 * VOXEL[2] + offset[1]
    return ((y - cy) ** 2 + (x - cx) ** 2 <= radius ** 2) & (z >= pad * VOXEL[0]) & (z < pad * VOXEL[0] + length)


def sphere(radius=300.0, pad=4):
    shape = (int(2 * radius / VOXEL[0]) + 2 * pad, int(2 * radius / VOXEL[1]) + 2 * pad,
             int(2 * radius / VOXEL[2]) + 2 * pad)
    z, y, x = grid_nm(shape)
    centre = [(n - 1) / 2 * v for n, v in zip(shape, VOXEL)]
    return (z - centre[0]) ** 2 + (y - centre[1]) ** 2 + (x - centre[2]) ** 2 <= radius ** 2


def y_shape(radius=80.0, arm=800.0):
    """Three round arms in the XY plane meeting at one point, 120 degrees apart."""
    half = arm + 2 * radius
    shape = (int(2 * radius / VOXEL[0]) + 8, int(2 * half / VOXEL[1]) + 8, int(2 * half / VOXEL[2]) + 8)
    z, y, x = grid_nm(shape)
    centre = np.array([(n - 1) / 2 * v for n, v in zip(shape, VOXEL)]) + (7.0, 3.0, 2.0)
    mask = np.zeros(shape, bool)
    for angle in (90.0, 210.0, 330.0):
        dy, dx = math.sin(math.radians(angle)), math.cos(math.radians(angle))
        along = np.clip((y - centre[1]) * dy + (x - centre[2]) * dx, 0.0, arm)    # nearest point on the arm's axis
        mask |= ((z - centre[0]) ** 2 + (y - centre[1] - along * dy) ** 2
                 + (x - centre[2] - along * dx) ** 2 <= radius ** 2)
    return mask


def tube(centreline_nm, radius, pad=4):
    """Every voxel within ``radius`` nm of a densely sampled centreline (nm, Z Y X):
    a round tube with hemispherical ends, placed wherever the curve falls on the grid."""
    curve = np.asarray(centreline_nm, float)
    curve = curve - (curve.min(axis=0) - radius - pad * np.array(VOXEL))
    shape = np.ceil((curve.max(axis=0) + radius + pad * np.array(VOXEL)) / VOXEL).astype(int) + 1
    centres = np.indices(shape).reshape(3, -1).T * VOXEL
    return (cKDTree(curve).query(centres)[0] <= radius).reshape(shape)


def arc(radius_of_curvature, degrees, plane, n=6000):
    t = np.linspace(0.0, math.radians(degrees), n)
    a, b, flat = radius_of_curvature * np.cos(t), radius_of_curvature * np.sin(t), np.zeros(n)
    return {"xy": np.stack([flat + 3.1, a, b], axis=1), "xz": np.stack([a, flat + 2.3, b], axis=1)}[plane]


class SmoothedLengthTests(SimpleTestCase):
    """The raw cable length runs long on anisotropic voxels; the smoothed one must not."""

    def test_cylinder_between_two_z_planes(self):
        # The worst case: the axis lies exactly between two Z planes and two Y rows, so the
        # skeleton hops between them. (Before end caps the dive into the flat ends' corners
        # left this 8 % long.)
        m = measure_morphology(cylinder_x(offset=(0.0, 0.0)), VOXEL)
        self.assertGreater(m.length_nm, 2.5 * LENGTH)
        self.assertAlmostEqual(m.length_smoothed_nm, LENGTH, delta=0.02 * LENGTH)
        self.assertEqual((m.branch_points, m.endpoints), (0, 2))        # zigzag, not spurious branches
        self.assertGreater(m.longest_path_nm / m.end_to_end_nm, 2.5)    # what the raw path would give
        self.assertLess(m.tortuosity, 1.02)

    def test_capsules_on_and_off_the_grid(self):
        tip_to_tip = LENGTH + 2 * RADIUS
        for offset in ((0.0, 0.0), (7.0, 2.0)):
            with self.subTest(offset=offset):
                m = measure_morphology(capsule_x(offset=offset), VOXEL)
                self.assertAlmostEqual(m.length_smoothed_nm, tip_to_tip, delta=0.02 * tip_to_tip)
                self.assertGreater(m.length_nm, 1.05 * tip_to_tip)
                # Straight reads straight: the ends are carried to the tips along the axis
                # (the skeleton's own ends sit beside the tips, which read 1.04 here).
                self.assertAlmostEqual(m.tortuosity, 1.0, delta=0.015)

    def test_slanted_and_curved_tubes_of_known_length(self):
        start = np.array([1.3, 2.1, 0.7])
        slanted = np.linspace(start, start + 1600.0 * np.array([math.sin(math.radians(30)), 0.0,
                                                                math.cos(math.radians(30))]), 4000)
        cases = [("30 degrees in XZ", slanted, 1600.0), ("half circle in XY", arc(600.0, 180, "xy"), math.pi * 600.0),
                 ("half circle in XZ", arc(600.0, 180, "xz"), math.pi * 600.0)]
        for name, centreline, length in cases:
            with self.subTest(name):
                m = measure_morphology(tube(centreline, RADIUS), VOXEL)
                true = length + 2 * RADIUS      # tip to tip along the centreline
                self.assertAlmostEqual(m.length_smoothed_nm, true, delta=0.03 * true)
                self.assertGreater(m.length_nm, 1.07 * true)             # what the raw length reads
                self.assertEqual((m.branch_points, m.endpoints), (0, 2))
                # Half circle: arc / chord = pi / 2 between the tube's centres of curvature ends.
                expected = 1.0 if "degrees" in name else None
                if expected:
                    self.assertAlmostEqual(m.tortuosity, expected, delta=0.01)
                else:
                    self.assertAlmostEqual(m.tortuosity, m.longest_path_smoothed_nm / m.end_to_end_nm)
                    self.assertGreater(m.tortuosity, 1.3)

    def test_y_branch_arms_add_up(self):
        m = measure_morphology(y_shape(), VOXEL)
        true = 3 * 800.0 + 3 * 80.0             # three arms, each to its tip
        self.assertAlmostEqual(m.length_smoothed_nm, true, delta=0.03 * true)
        self.assertGreater(m.length_nm, 1.05 * true)

    def test_straight_paths_are_unchanged_and_zigzag_is_removed(self):
        x = np.arange(0.0, 1601.0, 8.0)
        straight = np.stack([np.zeros_like(x), np.zeros_like(x), x], axis=1)
        edges = np.stack([np.arange(len(x) - 1), np.arange(1, len(x))], axis=1)
        self.assertAlmostEqual(smoothed_cable_length_nm(straight, edges), 1600.0, places=6)
        hopping = straight.copy()
        hopping[1:-1:2, 0] = 30.0               # every other vertex one Z voxel up
        raw = float(np.linalg.norm(np.diff(hopping, axis=0), axis=1).sum())
        self.assertGreater(raw, 3 * 1600.0)
        self.assertAlmostEqual(smoothed_cable_length_nm(hopping, edges), 1600.0, delta=0.02 * 1600.0)
        # The ends never move, and a path too short to smooth is returned as is.
        smoothed = smooth_path(hopping, 200.0)
        np.testing.assert_array_equal(smoothed[[0, -1]], hopping[[0, -1]])
        np.testing.assert_array_equal(smooth_path(hopping[:2], 200.0), hopping[:2])

    def test_branches_cover_every_edge_once(self):
        # A Y (node 1) with a loop hanging off one arm (node 4), and a separate closed ring.
        edges = np.array([[0, 1], [1, 2], [1, 3], [3, 4], [4, 5], [5, 6], [6, 4], [7, 8], [8, 9], [9, 7]])
        paths = skeleton_branches(10, edges)
        walked = sorted(tuple(sorted(pair)) for path in paths for pair in zip(path, path[1:]))
        self.assertEqual(walked, sorted(tuple(sorted(e)) for e in edges.tolist()))
        self.assertIn([7, 8, 9, 7], paths)
        # Repeated edges and self-loops must not trap the walk.
        doubled = np.array([[0, 1], [1, 0], [1, 2], [2, 2], [2, 3]])
        self.assertEqual(skeleton_branches(4, doubled), [[0, 1, 2, 3]])
        line = np.array([[0.0, 0.0, 8.0 * i] for i in range(4)])
        self.assertAlmostEqual(smoothed_cable_length_nm(line, doubled), 24.0)
        # Branch points stay fixed: each path starts and ends on a node or closes on itself.
        degree = np.bincount(edges.ravel(), minlength=10)
        for path in paths:
            self.assertTrue(path[0] == path[-1] or (degree[path[0]] != 2 and degree[path[-1]] != 2))

    def test_method_version_names_the_parameters(self):
        from annotation.morphology import METHOD_VERSION, SMOOTH_PASSES, SMOOTH_WINDOW_NM

        self.assertTrue(METHOD_VERSION.startswith("morphology/9 "))
        self.assertIn("surface: marching cubes, isotropic sigma 16 nm, cut at the voxel volume, sphericity from the "
                      "same surface's volume;", METHOD_VERSION)
        self.assertIn(f"{SMOOTH_WINDOW_NM:g} nm x {SMOOTH_PASSES}", METHOD_VERSION)
        self.assertIn("tortuosity: smoothed longest path / end-to-end", METHOD_VERSION)
        self.assertIn("short_object: smoothed length < 1.5 x largest width", METHOD_VERSION)
        self.assertIn("ends carried to the surface along the local axis from 2 radii in by following "
                      "cross-section centres round bends, not at data edges, short unbranched objects along "
                      "their centre curve, closed rings once round, kept inside the object,", METHOD_VERSION)
        self.assertIn("TEASAR cable of the largest 26-connected piece", METHOD_VERSION)
        self.assertIn("fragmented: 5% of the voxels or more outside it;", METHOD_VERSION)
        self.assertIn("objects on an array face skeletonised inside a 1-voxel margin", METHOD_VERSION)
        self.assertIn("width: largest inscribed sphere along the smoothed, end-capped centreline, tips (sphere x 1.2 "
                      "reaches the end) left out, moved to the largest inscribed diameter when the rest is shorter "
                      "than its radius;", METHOD_VERSION)

    def test_short_object_flags_round_objects_only(self):
        ball = measure_morphology(sphere(), VOXEL)
        self.assertLess(ball.length_smoothed_nm, 1.5 * ball.width_max_nm)
        self.assertEqual((ball.short_object, ball.row()["short_object"]), (True, "true"))
        rod = measure_morphology(capsule_x(), VOXEL)
        self.assertEqual((rod.short_object, rod.row()["short_object"]), (False, "false"))
        # The threshold itself: flagged strictly below 1.5 widths.
        self.assertFalse(Morphology(length_smoothed_nm=300.0, width_max_nm=200.0).short_object)
        self.assertTrue(Morphology(length_smoothed_nm=299.0, width_max_nm=200.0).short_object)
        # No skeleton, no width: the flag is empty, not false.
        self.assertIsNone(Morphology().short_object)
        self.assertEqual(Morphology().row()["short_object"], "")

    def test_no_skeleton_has_zero_length(self):
        dust = np.zeros((10, 10, 10), bool)
        dust[2:5, 2:5, 2:5] = True
        m = measure_morphology(dust, VOXEL)
        self.assertEqual((m.length_nm, m.length_smoothed_nm), (0.0, 0.0))
        self.assertEqual(m.row()["length_smoothed_um"], "0.0")


def straight_capsule(direction, tip_to_tip, radius):
    """A capsule of the given tip-to-tip length along ``direction`` (Z, Y, X), off the grid."""
    direction = np.asarray(direction, float) / np.linalg.norm(direction)
    start = np.array([11.0, 3.0, 5.0])
    return tube(np.linspace(start, start + (tip_to_tip - 2 * radius) * direction, 2000), radius)


class EndCapTests(SimpleTestCase):
    """Skeleton ends are carried to the object's tips, except where the data stops."""

    def test_straight_capsules_read_straight_in_every_orientation(self):
        tip_to_tip, radius = 1000.0, 100.0
        for name, direction in (("X", (0, 0, 1)), ("Y", (0, 1, 0)), ("Z", (1, 0, 0)), ("XZ", (1, 0, 1)),
                                ("YZ", (1, 1, 0)), ("diagonal", (1, 1, 1))):
            with self.subTest(name):
                m = measure_morphology(straight_capsule(direction, tip_to_tip, radius), VOXEL)
                self.assertAlmostEqual(m.length_smoothed_nm, tip_to_tip, delta=0.03 * tip_to_tip)
                self.assertAlmostEqual(m.end_to_end_nm, tip_to_tip, delta=0.03 * tip_to_tip)
                self.assertAlmostEqual(m.tortuosity, 1.0, delta=0.01)
                self.assertAlmostEqual(m.longest_path_smoothed_nm, m.tortuosity * m.end_to_end_nm, places=6)
                self.assertEqual((m.length_method, m.row()["length_method"]), ("skeleton", "skeleton"))

    def test_short_rod_along_z_is_its_extent(self):
        # Too short for two end stretches: the chord along the principal axis. Along Z nothing
        # can read finer than one 30 nm plane.
        for tip_to_tip in (300.0, 400.0, 500.0):
            with self.subTest(tip_to_tip):
                mask = straight_capsule((1, 0, 0), tip_to_tip, 100.0)
                m = measure_morphology(mask, VOXEL)
                planes = int(mask.any(axis=(1, 2)).sum())
                self.assertAlmostEqual(m.length_smoothed_nm, planes * VOXEL[0], delta=1.0)
                self.assertAlmostEqual(m.length_smoothed_nm, tip_to_tip, delta=VOXEL[0] + 1.0)
                # Measured along its centre curve: said so in length_method. Straight, so the
                # curve is its own chord.
                self.assertEqual((m.length_method, m.row()["length_method"]), ("centre_curve", "centre_curve"))
                self.assertAlmostEqual(m.tortuosity, 1.0, places=6)
                self.assertEqual(m.row()["tortuosity"], repr(m.tortuosity))
                self.assertAlmostEqual(m.end_to_end_nm, m.length_smoothed_nm, places=6)
                self.assertAlmostEqual(m.longest_path_smoothed_nm, m.length_smoothed_nm, places=6)

    def test_the_rule_that_picks_the_centre_curve(self):
        # Unbranched, and less than max(100 nm, one radius) of path left after 2 radii at each
        # end: about 2.5 widths. Radius 100 nm: 400 nm long is a line, 800 nm is not.
        self.assertEqual(measure_morphology(straight_capsule((0, 0, 1), 400.0, 100.0), VOXEL).length_method,
                         "centre_curve")
        self.assertEqual(measure_morphology(straight_capsule((0, 0, 1), 800.0, 100.0), VOXEL).length_method, "skeleton")
        # A sphere is a line (its diameter); a branched object never is; nothing without a skeleton.
        ball = measure_morphology(sphere(), VOXEL)
        self.assertEqual(ball.length_method, "centre_curve")
        self.assertAlmostEqual(ball.tortuosity, 1.0, delta=0.02)
        self.assertAlmostEqual(ball.length_smoothed_nm, 600.0, delta=VOXEL[0])
        self.assertEqual(measure_morphology(y_shape(), VOXEL).length_method, "skeleton")
        self.assertEqual((Morphology().length_method, Morphology().row()["length_method"]), (None, ""))

    def test_short_bent_objects_are_followed_round_the_bend(self):
        # A quarter circle, 2 and 4 widths long (centre curve and skeleton method). A straight
        # line through either would read about 10 % short.
        radius = 100.0
        for widths, method in ((2.0, "centre_curve"), (4.0, "skeleton")):
            with self.subTest(widths):
                centre_length = widths * 2 * radius - 2 * radius
                rho = centre_length / (math.pi / 2)
                t = np.linspace(0.0, math.pi / 2, 1500)
                curve = np.stack([np.full_like(t, 11.0), rho * (1 - np.cos(t)) + 3.0, rho * np.sin(t) + 5.0], axis=1)
                m = measure_morphology(tube(curve, radius), VOXEL)
                true = centre_length + 2 * radius
                self.assertEqual(m.length_method, method)
                self.assertAlmostEqual(m.length_smoothed_nm, true, delta=0.04 * true)
                # The two tips are a chord apart, clearly less than the path; tortuosity says so
                # on both methods (the centreline's arc over its chord is 1.11).
                self.assertLess(m.end_to_end_nm, 0.97 * m.length_smoothed_nm)
                self.assertEqual(m.tortuosity, m.longest_path_smoothed_nm / m.end_to_end_nm)
                self.assertGreater(m.tortuosity, 1.03)
                self.assertLess(m.tortuosity, 1.2)

    def test_short_object_cut_off_at_the_data_edge_stays_on_the_skeleton(self):
        # Short enough for the centre curve, but one end is where the data stops: nothing moved.
        mask = straight_capsule((0, 0, 1), 400.0, 100.0)
        last = int(np.flatnonzero(mask.any(axis=(0, 1)))[-1]) - 8
        mask = mask[:, :, :last + 1]
        layer = (0, mask.shape[0], 0, mask.shape[1], last, last + 1)
        smoothed, (capped, centre_curve) = self.capped(mask, [layer])
        self.assertFalse(centre_curve)
        np.testing.assert_array_equal(capped, smoothed)
        self.assertEqual(measure_morphology(mask, VOXEL, cut_boxes=[layer]).length_method, "skeleton")
        self.assertEqual(measure_morphology(mask, VOXEL).length_method, "centre_curve")

    def cut_capsule(self):
        """A capsule along X cut off by the array's +X face, and that face's voxel layer."""
        mask = capsule_x()[:, :, :120]
        self.assertTrue(mask[:, :, -1].any())
        return mask, (0, mask.shape[0], 0, mask.shape[1], mask.shape[2] - 1, mask.shape[2])

    def capped(self, mask, cut_boxes):
        skeleton = skeletonize_mask(mask, VOXEL)
        vertices = np.asarray(skeleton.vertices, float)
        edges = np.asarray(skeleton.edges, np.int64).reshape(-1, 2)
        smoothed = smooth_skeleton(vertices, edges)
        radii = skeleton_radii_nm(mask, vertices, VOXEL)
        return smoothed, cap_ends(mask, VOXEL, smoothed, edges, radii, cut_boxes=cut_boxes)

    def test_end_on_a_data_edge_is_not_moved(self):
        mask, layer = self.cut_capsule()
        smoothed, (capped, centre_curve) = self.capped(mask, [layer])
        self.assertFalse(centre_curve)
        at_cut, free = int(np.argmax(smoothed[:, 2])), int(np.argmin(smoothed[:, 2]))
        np.testing.assert_array_equal(capped[at_cut], smoothed[at_cut])
        # The free end goes to the rounded tip, on the axis (capsule_x: 4 voxels of padding).
        tip_x = 4 * VOXEL[2] - RADIUS + RADIUS
        self.assertAlmostEqual(capped[free][2], tip_x, delta=VOXEL[2])
        self.assertGreater(np.linalg.norm(capped[free] - smoothed[free]), 30.0)
        # Without the layer the cut end would be treated as a tip too.
        _, (unaware, _) = self.capped(mask, ())
        self.assertGreater(np.linalg.norm(unaware[at_cut] - smoothed[at_cut]), 5.0)
        # measure_morphology passes the layers on.
        cut = measure_morphology(mask, VOXEL, cut_boxes=[layer])
        self.assertNotEqual(cut.end_to_end_nm, measure_morphology(mask, VOXEL).end_to_end_nm)

    def test_edge_layers_of_the_two_commands(self):
        from types import SimpleNamespace

        from annotation.volume_measure import outer_face_layers

        tile = SimpleNamespace(lo=lambda a: (0, 100, 200)[a], hi=lambda a: (50, 300, 600)[a])
        window = (0, 20, 150, 250, 560, 600)
        layers = stitching_measure.edge_layers({(0, 5, "t"), (0, 0, "t")}, {"t": tile}, window)
        # -z: the tile's first Z plane; +x: its last X column; both in window coordinates.
        self.assertEqual(layers, [(0, 1, -50, 150, -360, 40), (0, 50, -50, 150, 39, 40)])
        self.assertEqual(stitching_measure.edge_layers(set(), {"t": tile}, window), [])
        volume = (0, 50, 0, 300, 0, 600)
        self.assertEqual(outer_face_layers((0, 18, 152, 248, 562, 600), volume, window),
                         [(0, 1, 0, 100, 0, 40), (0, 20, 0, 100, 39, 40)])
        self.assertEqual(outer_face_layers((2, 18, 152, 248, 562, 598), volume, window), [])


class ArrayFaceTests(SimpleTestCase):
    """An object on a face of its array is cut off where the data stops; kimimaro's border
    handling must not leave part of it without a skeleton."""

    def half_capsule(self):
        """A capsule 900 nm long along X lying against the +Z face of its array: the upper half
        is cut away. Each half of its length is within the 500 nm invalidation of the other."""
        mask = capsule_x(length=self.STRAIGHT)
        return mask[:mask.shape[0] // 2 + 1]

    STRAIGHT = 660.0

    def skeleton(self, mask, pad):
        from unittest import mock

        from annotation import measurements

        with mock.patch.object(measurements, "BORDER_PAD", pad):
            s = skeletonize_mask(mask, VOXEL)
        vertices, edges = np.asarray(s.vertices, float), np.asarray(s.edges, np.int64).reshape(-1, 2)
        return vertices, edges, float(np.linalg.norm(vertices[edges[:, 0]] - vertices[edges[:, 1]], axis=1).sum())

    def test_touches_array_face(self):
        from annotation.measurements import touches_array_face

        mask = np.zeros((5, 6, 7), bool)
        mask[2, 3, 3] = True
        self.assertFalse(touches_array_face(mask))
        for index in ((0, 3, 3), (4, 3, 3), (2, 0, 3), (2, 5, 3), (2, 3, 0), (2, 3, 6)):
            with self.subTest(index):
                face = mask.copy()
                face[index] = True
                self.assertTrue(touches_array_face(face))

    def test_object_lying_on_a_face_is_covered_end_to_end(self):
        mask = self.half_capsule()
        self.assertTrue(mask[-1].any())
        tip_to_tip = self.STRAIGHT + 2 * RADIUS
        vertices, _, cable = self.skeleton(mask, 1)
        extent = vertices[:, 2].max() - vertices[:, 2].min()
        self.assertGreater(extent, 0.9 * tip_to_tip)
        # In the array's own coordinates, inside the object.
        index = np.rint(vertices / np.array(VOXEL)).astype(int)
        self.assertTrue((index >= 0).all() and (index < mask.shape).all())
        self.assertTrue(mask[tuple(index.T)].all())
        # What kimimaro's border handling did with it: rooted on the face in mid-body, the
        # skeleton reached one end only.
        old_vertices, _, old_cable = self.skeleton(mask, 0)
        self.assertLess(old_vertices[:, 2].max() - old_vertices[:, 2].min(), 0.75 * extent)
        self.assertLess(old_cable, 0.75 * cable)
        m = measure_morphology(mask, VOXEL)
        self.assertEqual(m.length_nm, skeleton_length_nm(mask, VOXEL))
        self.assertGreater(m.length_nm, 0.9 * tip_to_tip)

    def test_object_touching_no_face_is_skeletonised_exactly_as_before(self):
        mask = capsule_x()
        new, new_edges, _ = self.skeleton(mask, 1)
        old, old_edges, _ = self.skeleton(mask, 0)
        np.testing.assert_array_equal(new, old)
        np.testing.assert_array_equal(new_edges, old_edges)


def tube_with_arm(arm_nm, radius=80.0, main_nm=2000.0):
    """A straight tube along X with one side arm along Y; ``arm_nm`` is from the main axis to the arm's tip."""
    start = np.array([11.0, 3.0, 5.0])
    main = np.linspace(start, start + np.array([0.0, 0.0, main_nm]), 2000)
    middle = start + np.array([0.0, 0.0, main_nm / 2])
    arm = np.linspace(middle, middle + np.array([0.0, arm_nm - radius, 0.0]), 800)
    return tube(np.vstack([main, arm]), radius)


class TeasarConstTests(StitchRunMixin, SimpleTestCase):
    """--teasar-const is a trial option: the default is the lab's 500 nm and gives the same numbers."""

    def test_default_is_the_labs_value(self):
        from annotation.measurements import TEASAR_CONST_NM

        mask = capsule_x()
        self.assertEqual(TEASAR_CONST_NM, 500.0)
        self.assertEqual(measure_morphology(mask, VOXEL), measure_morphology(mask, VOXEL, teasar_const_nm=500.0))
        self.assertEqual(skeleton_length_nm(mask, VOXEL), measure_morphology(mask, VOXEL).length_nm)

    def test_lower_const_finds_a_shorter_side_arm(self):
        # 450 nm from axis to tip at radius 80: lost at 500 (needs about const + radius), found at 300.
        mask = tube_with_arm(450.0)
        lab, trial = measure_morphology(mask, VOXEL), measure_morphology(mask, VOXEL, teasar_const_nm=300.0)
        self.assertEqual((lab.branch_points, lab.endpoints), (0, 2))
        self.assertEqual((trial.branch_points, trial.endpoints), (1, 3))
        true = 2000.0 + 2 * 80.0 + 450.0
        self.assertLess(lab.length_smoothed_nm, 0.88 * true)
        self.assertAlmostEqual(trial.length_smoothed_nm, true, delta=0.04 * true)
        # An unbranched object does not change.
        self.assertEqual(measure_morphology(capsule_x(), VOXEL, teasar_const_nm=300.0).length_nm,
                         measure_morphology(capsule_x(), VOXEL).length_nm)

    def test_invalid_values_are_refused(self):
        from annotation.measurements import MeasurementError

        for bad in (0, -5, float("nan"), "x"):
            with self.subTest(bad), self.assertRaises(MeasurementError):
                measure_morphology(capsule_x(), VOXEL, teasar_const_nm=bad)

    def test_stitch_measure_records_the_value(self):
        mask = region_cylinder((16, 40, 128), 2, 100.0, margin=4)
        tiles_dir = self.make_dir()
        write_mask_tiles(tiles_dir, SEAM_TILES_X, mask)
        work = self.stitch(tiles_dir, decide_all("yes"))
        err = self.call("stitch_measure", "--work", str(work), "--voxel-size-zyx", "30", "8", "8")
        self.assertIn("TEASAR const used: 500 nm\n", err)
        run = json.loads((work / "measure_run.json").read_text())
        self.assertEqual(run["teasar_const_nm"], 500.0)
        self.assertNotIn("--teasar-const", run["command"])
        default_rows = read_rows(work / "measurements.csv")
        err = self.call("stitch_measure", "--work", str(work), "--voxel-size-zyx", "30", "8", "8",
                        "--teasar-const", "300")
        self.assertIn("TEASAR const used: 300 nm (not the lab's 500 nm)", err)
        run = json.loads((work / "measure_run.json").read_text())
        self.assertEqual(run["teasar_const_nm"], 300.0)
        self.assertIn("--teasar-const 300", run["command"])
        self.assertEqual(read_rows(work / "measurements.csv"), default_rows)     # unbranched: same numbers
        with self.assertRaisesMessage(CommandError, "TEASAR const must be a positive number of nm"):
            self.call("stitch_measure", "--work", str(work), "--voxel-size-zyx", "30", "8", "8", "--teasar-const", "0")

    def test_readme_says_so_only_when_it_differs(self):
        default = "\n".join(stitching_deliver.readme_length_lines("Crop sentence.", 1000))
        self.assertNotIn("This run used TEASAR const", default)
        self.assertEqual(default, "\n".join(stitching_deliver.readme_length_lines("Crop sentence.", 1000, 500.0)))
        trial = "\n".join(stitching_deliver.readme_length_lines("Crop sentence.", 1000, 300.0))
        self.assertIn("**This run used TEASAR const 300 nm instead of the lab's 500 nm.**", trial)
        self.assertIn("not comparable", trial)


class WidthTests(SimpleTestCase):
    def test_unrefined_radius_is_the_anisotropic_distance_transform(self):
        mask = cylinder_x()
        skeleton = skeletonize_mask(mask, VOXEL)
        index = np.rint(np.asarray(skeleton.vertices) / VOXEL).astype(int)
        # Vertices are voxel centres in nm: voxel size was applied once, by vol_to_skel.
        np.testing.assert_allclose(index * VOXEL, skeleton.vertices)
        self.assertTrue(mask[tuple(index.T)].all())
        # Everything outside the array is background, hence the padding.
        edt = ndi.distance_transform_edt(np.pad(mask, 1), sampling=VOXEL)[tuple((index + 1).T)]
        radii = skeleton_radii_nm(mask, skeleton.vertices, VOXEL, refine=False)
        np.testing.assert_allclose(radii, edt, rtol=1e-9)
        refined = skeleton_radii_nm(mask, skeleton.vertices, VOXEL)
        self.assertTrue((refined >= radii).all())
        self.assertLessEqual(float((refined - radii).max()), VOXEL[0] / 2 + 1e-6)

    def test_cylinder_width_along_x(self):
        for offset in ((7.0, 2.0), (15.0, 4.0), (0.0, 0.0)):   # (15, 4) and (0, 0): axis between voxel centres
            with self.subTest(offset=offset):
                m = measure_morphology(cylinder_x(offset=offset), VOXEL)
                # Half a Z voxel is the accuracy the sampling allows.
                self.assertAlmostEqual(m.width_median_nm, 2 * RADIUS, delta=VOXEL[0] / 2)
                self.assertAlmostEqual(m.width_max_nm, 2 * RADIUS, delta=VOXEL[0] / 2)
                self.assertLessEqual(m.width_min_nm, m.width_median_nm)

    def test_capsule_width(self):
        # Rounded ends, as real mitochondria have: the tips are left out, so the mean is right too.
        # (In a flat-ended cylinder the skeleton dives into the corners of the end faces.)
        m = measure_morphology(capsule_x(), VOXEL)
        self.assertAlmostEqual(m.width_median_nm, 2 * RADIUS, delta=VOXEL[0] / 2)
        self.assertAlmostEqual(m.width_mean_nm, 2 * RADIUS, delta=VOXEL[0] / 2)
        self.assertAlmostEqual(m.width_max_nm, 2 * RADIUS, delta=VOXEL[0] / 2)
        # Tip to tip: the ends are carried to the rounded tips.
        self.assertAlmostEqual(m.end_to_end_nm, LENGTH + 2 * RADIUS, delta=0.01 * (LENGTH + 2 * RADIUS))
        area = 2 * math.pi * RADIUS * LENGTH + 4 * math.pi * RADIUS ** 2
        self.assertAlmostEqual(m.surface_area_nm2, area, delta=0.04 * area)

    def test_cylinder_width_along_z(self):
        m = measure_morphology(cylinder_z(), VOXEL)
        self.assertAlmostEqual(m.width_median_nm, 2 * RADIUS, delta=VOXEL[1])
        self.assertAlmostEqual(m.width_max_nm, 2 * RADIUS, delta=VOXEL[1])
        self.assertAlmostEqual(m.end_to_end_nm, 1500.0, delta=0.1 * 1500.0)

    def test_tips_are_left_out_and_weights_follow_cable(self):
        # A straight path along X: radius 100 in the middle, tapering to 0 at both ends.
        x = np.arange(0.0, 1001.0, 10.0)
        vertices = np.stack([np.zeros_like(x), np.zeros_like(x), x], axis=1)
        edges = np.stack([np.arange(100), np.arange(1, 101)], axis=1)
        radii = np.minimum(100.0, np.minimum(x, 1000.0 - x))
        mean, median, low, high = width_stats_nm(radii, vertices, edges)
        self.assertEqual((mean, median, low, high), (200.0, 200.0, 200.0, 200.0))
        # A blob: every vertex is within 1.5 radii of an end, so all are used.
        mean, median, low, high = width_stats_nm(np.full(101, 2000.0), vertices, edges)
        self.assertEqual((low, high), (4000.0, 4000.0))
        # The maximum is over every vertex, also the ones left out as tips.
        peak = radii.copy()
        peak[5] = 400.0
        self.assertEqual(width_stats_nm(peak, vertices, edges)[2:], (200.0, 800.0))
        # Sparse sampling: one long edge and many short ones; the mean follows cable, not vertex count.
        vertices = np.array([[0, 0, 0], [0, 0, 900], *[[0, 0, 900 + 10 * i] for i in range(1, 11)]], float)
        edges = np.stack([np.arange(11), np.arange(1, 12)], axis=1)
        radii = np.array([5.0, 5.0, *[15.0] * 10])
        mean, median, _, _ = width_stats_nm(radii, vertices, edges)
        self.assertLess(mean, 20.0)       # unweighted would be 2 * (2 * 5 + 10 * 15) / 12 = 26.7
        self.assertEqual(median, 10.0)


# --- widths on shapes of known width ---------------------------------------------

WIDTH_OFFSETS = ((0.0, 0.0, 0.0), (0.5, 0.0, 0.0), (0.37, 0.21, 0.43))     # voxels
DIRECTIONS = {"X": (0, 0, 1), "Z": (1, 0, 0), "oblique": (1, 1, 1)}


def round_solid(points_nm, radii_nm, offset=(0.0, 0.0, 0.0), voxel=VOXEL, pad=3):
    """Every voxel centre inside one of the spheres ``radii_nm`` at ``points_nm`` (densely
    sampled along a curve), shifted ``offset`` voxels on the grid."""
    voxel = np.asarray(voxel, float)
    points = np.asarray(points_nm, float)
    radii = np.broadcast_to(np.asarray(radii_nm, float), len(points))
    low = (points - radii[:, None]).min(axis=0) - (pad + np.asarray(offset)) * voxel
    shape = np.ceil(((points + radii[:, None]).max(axis=0) - low) / voxel).astype(int) + pad
    mask = np.zeros(shape, bool)
    for point, radius in zip(points - low, radii):
        first = np.maximum(np.floor((point - radius) / voxel).astype(int), 0)
        last = np.ceil((point + radius) / voxel).astype(int) + 1
        z, y, x = (np.arange(a, b) * v - c for a, b, v, c in zip(first, last, voxel, point))
        box = tuple(slice(a, a + len(g)) for a, g in zip(first, (z, y, x)))
        mask[box] |= z[:, None, None] ** 2 + y[None, :, None] ** 2 + x[None, None, :] ** 2 <= radius ** 2
    return mask


def width_capsule(width, aspect, direction="X", offset=(0.0, 0.0, 0.0), voxel=VOXEL):
    """A capsule ``width`` nm wide and ``aspect`` times as long, tip to tip (1: a sphere)."""
    unit = np.asarray(DIRECTIONS[direction], float)
    unit /= np.linalg.norm(unit)
    straight = width * (aspect - 1)
    along = np.linspace(0.0, straight, max(int(straight / 4), 1) + 1)
    return round_solid(along[:, None] * unit, width / 2, offset, voxel)


def dumbbell(ball, neck, distance, direction="X", offset=(0.0, 0.0, 0.0)):
    """Two balls of diameter ``ball``, ``distance`` apart, joined by a rod of diameter ``neck``."""
    unit = np.asarray(DIRECTIONS[direction], float)
    unit /= np.linalg.norm(unit)
    along = np.linspace(0.0, distance, int(distance / 4) + 1)
    radii = np.full(len(along), neck / 2)
    radii[[0, -1]] = ball / 2
    return round_solid(along[:, None] * unit, radii, offset)


def widths(mask, voxel=VOXEL):
    m = measure_morphology(mask, voxel)
    return m.width_mean_nm, m.width_median_nm, m.width_min_nm, m.width_max_nm


class TrueWidthTests(SimpleTestCase):
    """Mean, median and minimum on shapes whose width is known. Tolerances are the errors
    measured on 4,000 shapes (docs/engineering/stitching.md, "Width accuracy"), rounded up."""

    def assertOrdered(self, values):
        mean, median, low, high = values
        self.assertLessEqual(low, median)
        self.assertLessEqual(median, high)
        self.assertLessEqual(low, mean)
        self.assertLessEqual(mean, high)

    def assertWidth(self, mask, true, share=0.06, low_share=0.12):
        mean, median, low, high = values = widths(mask)
        self.assertOrdered(values)
        self.assertAlmostEqual(mean, true, delta=share * true)
        self.assertAlmostEqual(median, true, delta=share * true)
        self.assertAlmostEqual(low, true, delta=low_share * true)
        return values

    def test_sphere_300_nm(self):
        # morphology/7 read 139 / 132 / 79: vertices beside the surface only.
        for offset in WIDTH_OFFSETS:
            with self.subTest(offset):
                mean, median, low, high = self.assertWidth(width_capsule(300, 1, offset=offset), 300)
                self.assertEqual((mean, median, low), (high, high, high))       # nothing between its tips

    def test_sphere_800_nm(self):
        # morphology/7 read 289 / 288 / 267.
        mean, median, low, high = self.assertWidth(width_capsule(800, 1), 800)
        self.assertEqual((mean, median, low), (high, high, high))

    def test_capsule_300_by_600_nm_along_z(self):
        # morphology/7 read 202 / 199 / 145.
        for offset in WIDTH_OFFSETS:
            with self.subTest(offset):
                self.assertWidth(width_capsule(300, 2, "Z", offset), 300)

    def test_one_true_width_in_every_orientation(self):
        errors = []
        for width, aspects in ((200, (1, 1.3, 2, 2.5, 3, 6)), (300, (1.1, 1.6, 2.5, 4)), (500, (1.3, 2.5))):
            for aspect in aspects:
                for index, direction in enumerate(DIRECTIONS):
                    with self.subTest(width=width, aspect=aspect, direction=direction):
                        mean, median, _, _ = self.assertWidth(
                            width_capsule(width, aspect, direction, WIDTH_OFFSETS[index]), width)
                        errors.append((abs(mean / width - 1), abs(median / width - 1)))
        self.assertLess(np.mean(errors), 0.02)          # measured 0.006

    def test_150_nm_is_five_planes_and_less_certain(self):
        for aspect in (1, 1.6, 3):
            for direction, offset in zip(DIRECTIONS, WIDTH_OFFSETS):
                with self.subTest(aspect=aspect, direction=direction):
                    self.assertWidth(width_capsule(150, aspect, direction, offset), 150, share=0.10)

    def test_isotropic_voxels(self):
        for direction in DIRECTIONS:
            with self.subTest(direction):
                mean, median, low, _ = widths(width_capsule(200, 1.6, direction, voxel=(8.0,) * 3), (8.0,) * 3)
                for value in (mean, median, low):
                    self.assertAlmostEqual(value, 200, delta=0.05 * 200)

    def test_bent_capsules(self):
        for aspect, degrees in ((2.5, 60), (3, 120), (6, 90)):
            with self.subTest(aspect=aspect, degrees=degrees):
                angle = math.radians(degrees)
                t = np.linspace(0.0, angle, 300)
                bend = 200 * (aspect - 1) / angle
                curve = np.stack([0 * t, bend * np.sin(t), bend * np.cos(t)], axis=1)
                self.assertWidth(round_solid(curve, 100, WIDTH_OFFSETS[2]), 200)

    def test_nothing_jumps_as_the_aspect_ratio_grows(self):
        # Through the vanishing body (aspect 1 to 2.2) and the switch from centre curve to skeleton.
        aspects = (1, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.8, 2, 2.2, 2.4, 2.5, 2.6, 2.7, 2.8, 2.9, 3, 3.5, 4, 5, 6)
        for direction in ("X", "Z"):
            with self.subTest(direction):
                measured = [measure_morphology(width_capsule(300, a, direction, WIDTH_OFFSETS[2]), VOXEL)
                            for a in aspects]
                self.assertEqual({m.length_method for m in measured}, {"centre_curve", "skeleton"})
                for field in ("width_mean_nm", "width_median_nm", "width_min_nm"):
                    steps = np.abs(np.diff([getattr(m, field) for m in measured]))
                    self.assertLess(steps.max(), 0.05 * 300, field)

    def test_nothing_jumps_on_a_tapered_rod(self):
        # A cone from 300 to 180 nm: its body does not start at its widest place, so without the
        # gradual change to the largest inscribed diameter the mean would drop at once.
        means = []
        for distance in (80, 100, 120, 140, 160, 180, 200, 220, 240, 270, 300, 400, 500, 600):
            along = np.linspace(0.0, distance, distance // 2)
            solid = round_solid(np.stack([0 * along, 0 * along, along], axis=1), 150 - 60 * along / distance,
                                WIDTH_OFFSETS[2])
            values = widths(solid)
            self.assertOrdered(values)
            means.append(values[0])
        self.assertLess(np.abs(np.diff(means)).max(), 0.06 * 300)
        self.assertAlmostEqual(means[-1], 240, delta=0.05 * 240)

    def test_dumbbell_neck_shows_in_the_minimum(self):
        for ball, neck, distance in ((400, 120, 700), (500, 160, 900), (400, 200, 600)):
            for direction, offset in zip(DIRECTIONS, WIDTH_OFFSETS):
                with self.subTest(neck=neck, direction=direction):
                    mean, median, low, high = values = widths(dumbbell(ball, neck, distance, direction, offset))
                    self.assertOrdered(values)
                    self.assertAlmostEqual(low, neck, delta=0.10 * neck)
                    self.assertAlmostEqual(high, ball, delta=0.06 * ball)
                    self.assertGreater(mean, 1.1 * neck)

    def test_volume_agrees_with_width_and_length(self):
        # A capsule holds slightly less than a cylinder of its width and length.
        for aspect in (2, 2.5, 3, 4, 6):
            for direction, offset in zip(DIRECTIONS, WIDTH_OFFSETS):
                with self.subTest(aspect=aspect, direction=direction):
                    mask = width_capsule(300, aspect, direction, offset)
                    m = measure_morphology(mask, VOXEL)
                    ratio = mask.sum() * math.prod(VOXEL) / (math.pi / 4 * m.width_mean_nm ** 2 * m.length_smoothed_nm)
                    self.assertGreater(ratio, 0.6)
                    self.assertLess(ratio, 1.3)

    def test_order_on_every_kind_of_shape(self):
        sheet, thick, block = (np.zeros((14, 60, 60), bool) for _ in range(3))
        sheet[6, 8:50, 8:50] = thick[6:8, 8:50, 8:50] = block[4:9, 20:40, 20:40] = True
        line = np.zeros((9, 9, 200), bool)
        line[4, 4, 20:180] = True
        z, y, x = grid_nm((14, 130, 130))
        ring = np.hypot(np.hypot(y - 520, x - 520) - 350, z - 200) <= 90
        balls = round_solid([[0, 0, 0], [0, 0, 700]], [150, 90])
        shapes = {"sheet": sheet, "two planes": thick, "line": line, "block": block, "ring": ring, "balls": balls,
                  "Y": y_shape(), "sphere": width_capsule(200, 1.2, "oblique", WIDTH_OFFSETS[2]),
                  "oblate": rasterised("oblate", 0, 20_000, VOXEL, WIDTH_OFFSETS[2])[0]}
        for name, mask in shapes.items():
            with self.subTest(name):
                self.assertOrdered(widths(mask))
        single = np.zeros((9, 9, 9), bool)
        single[4, 4, 4] = True
        self.assertEqual(widths(single), (None,) * 4)       # dust: no skeleton, no width
        # A ring has no tips and one width; one plane reads the distance between the planes beside it.
        self.assertAlmostEqual(widths(ring)[0], 180, delta=0.06 * 180)
        self.assertAlmostEqual(widths(sheet)[1], 2 * VOXEL[0], delta=2.0)
        # Two loose balls: only the larger is measured, and it has no body, so one width.
        for value in widths(balls):
            self.assertAlmostEqual(value, 300, delta=0.06 * 300)

    def test_cut_off_end_is_measured_up_to_the_cut(self):
        # Half a capsule, cut at the array's +X face: the width does not depend on whether the cut
        # is known, because the end is left out either way (the cut limits the sphere like a tip).
        mask = width_capsule(300, 5)
        mask = mask[:, :, :mask.shape[2] // 2]
        layer = (0, mask.shape[0], 0, mask.shape[1], mask.shape[2] - 1, mask.shape[2])
        cut = measure_morphology(mask, VOXEL, cut_boxes=[layer])
        for value in (cut.width_mean_nm, cut.width_median_nm, cut.width_min_nm):
            self.assertAlmostEqual(value, 300, delta=0.06 * 300)
        whole = measure_morphology(mask, VOXEL)
        self.assertEqual((cut.width_mean_nm, cut.width_min_nm), (whole.width_mean_nm, whole.width_min_nm))
        self.assertNotEqual(cut.length_smoothed_nm, whole.length_smoothed_nm)


# --- surface area and sphericity on analytic shapes ----------------------------

def spheroid_area(a, c):
    """Exact area of a spheroid with equatorial radius ``a`` and polar semi-axis ``c``."""
    if c > a:
        e = math.sqrt(1 - a * a / (c * c))
        return 2 * math.pi * a * a * (1 + c / (a * e) * math.asin(e))
    if c < a:
        e = math.sqrt(1 - c * c / (a * a))
        return 2 * math.pi * a * a * (1 + (1 - e * e) / e * math.atanh(e))
    return 4 * math.pi * a * a


def analytic_shape(kind, axis, scale):
    """``(exact volume nm^3, exact area nm^2, inside(points), half extent nm)`` of a shape of
    size ``scale`` nm with its long (or short, for oblate) axis along array ``axis``."""
    s = scale
    if kind == "sphere":
        return 4 / 3 * math.pi * s ** 3, 4 * math.pi * s ** 2, lambda p: (p ** 2).sum(-1) <= s * s, s
    if kind == "capsule":       # radius s, straight part 4 s: aspect 3
        straight = 4 * s

        def inside(p):
            q = p.copy()
            q[..., axis] -= np.clip(p[..., axis], -straight / 2, straight / 2)
            return (q ** 2).sum(-1) <= s * s
        return (math.pi * s * s * straight + 4 / 3 * math.pi * s ** 3,
                2 * math.pi * s * straight + 4 * math.pi * s * s, inside, straight / 2 + s)
    c = {"prolate": 2.5, "oblate": 0.4}[kind] * s

    def inside(p):
        return sum((p[..., k] / s) ** 2 for k in range(3) if k != axis) + (p[..., axis] / c) ** 2 <= 1
    return 4 / 3 * math.pi * s * s * c, spheroid_area(s, c), inside, max(s, c)


def rasterised(kind, axis, n_voxels, voxel, offset):
    """The shape scaled to an exact volume of ``n_voxels`` voxels, sampled at voxel centres:
    ``(mask, exact volume, exact area)``."""
    voxel = np.asarray(voxel, float)
    scale = (n_voxels * voxel.prod() / analytic_shape(kind, axis, 1.0)[0]) ** (1 / 3)
    volume, area, inside, half = analytic_shape(kind, axis, scale)
    n = np.ceil(2 * half / voxel).astype(int) + 4
    centre = (n - 1) / 2 * voxel + np.asarray(offset) * voxel
    grid = np.stack(np.meshgrid(*[np.arange(k) * voxel[i] for i, k in enumerate(n)], indexing="ij"), -1)
    return inside(grid - centre), volume, area


ANALYTIC_SHAPES = (("sphere", 0), ("capsule", 2), ("capsule", 0), ("prolate", 2), ("prolate", 0),
                   ("oblate", 2), ("oblate", 0))
SUB_VOXEL_OFFSETS = ((0.0, 0.0, 0.0), (0.37, 0.21, 0.43), (0.5, 0.5, 0.5))
# voxels: (largest |area error| of one object, |mean area error| over the 21 objects,
# largest |sphericity - exact sphericity|). Measured worst cases at (30, 8, 8) / (8, 8, 8) nm are
# in docs/engineering/stitching.md; morphology/6 read up to -58 % and sphericity 1.9 at 200-500.
SURFACE_TOLERANCE = {200: (0.20, 0.10, 0.13), 500: (0.13, 0.07, 0.10), 2_000: (0.06, 0.03, 0.05),
                     10_000: (0.03, 0.015, 0.025), 50_000: (0.03, 0.015, 0.025), 200_000: (0.03, 0.015, 0.025)}


class SurfaceAreaTests(SimpleTestCase):
    """Surface area and sphericity against exact values, from 200 to 200,000 voxels."""

    def check_voxel_size(self, voxel):
        for n_voxels, (one, mean, sph) in SURFACE_TOLERANCE.items():
            errors = []
            for kind, axis in ANALYTIC_SHAPES:
                for offset in SUB_VOXEL_OFFSETS:
                    mask, volume, area = rasterised(kind, axis, n_voxels, voxel, offset)
                    m = measure_morphology(mask, voxel)
                    name = f"{kind} along {'ZYX'[axis]}, {n_voxels} voxels, offset {offset}"
                    error = m.surface_area_nm2 / area - 1
                    errors.append(error)
                    self.assertLess(abs(error), one, name)
                    self.assertLessEqual(m.sphericity, 1.0, name)
                    self.assertLess(abs(m.sphericity - sphericity(volume, area)), sph, name)
            self.assertLess(abs(float(np.mean(errors))), mean, f"{n_voxels} voxels")

    def test_analytic_shapes_on_anisotropic_voxels(self):
        self.check_voxel_size(VOXEL)

    def test_analytic_shapes_on_isotropic_voxels(self):
        self.check_voxel_size((8.0, 8.0, 8.0))

    def test_sphericity_never_exceeds_one(self):
        # Area and volume come from one closed surface, so the isoperimetric inequality holds
        # whatever the mask: single voxels, one-voxel sheets and rods, random blobs, speckle in
        # many pieces, on several voxel shapes. Nothing is clamped.
        rng = np.random.default_rng(0)
        masks = [np.ones((1, 1, 1), bool), np.ones((1, 1, 2), bool), np.ones((1, 20, 20), bool),
                 np.ones((1, 1, 30), bool), np.ones((3, 3, 3), bool)]
        for _ in range(25):
            field = ndi.gaussian_filter(rng.random((16, 40, 40)), rng.uniform(1, 4))
            masks.append(field > np.quantile(field, rng.uniform(0.5, 0.98)))
        for _ in range(10):
            masks.append(rng.random((10, 30, 30)) < rng.uniform(0.01, 0.2))
        for kind, axis in ANALYTIC_SHAPES:
            masks += [rasterised(kind, axis, n, VOXEL, (0.5, 0.5, 0.5))[0] for n in (20, 50, 200, 500)]
        masks = [mask for mask in masks if mask.any()]     # a 20-voxel shape can miss every voxel centre
        for voxel in (VOXEL, (8.0, 8.0, 8.0), (40.0, 4.0, 4.0), (5.0, 5.0, 50.0)):
            for index, mask in enumerate(masks):
                area, volume = surface_mesh(mask, voxel)
                self.assertLessEqual(sphericity(volume, area), 1.0, f"mask {index} at {voxel}")

    def test_surface_keeps_the_voxel_volume(self):
        # The cut is at the level that keeps the voxel count, so the surface encloses about the
        # object's voxel volume. morphology/6's cut at 0.5 after smoothing enclosed 25-71 % less
        # at 200 voxels and 2-4 % less at 10,000 (measured on these shapes), while sphericity
        # paired its area with the full voxel volume.
        for n_voxels, tolerance in ((200, 0.20), (500, 0.10), (2_000, 0.03), (10_000, 0.015), (50_000, 0.01)):
            for kind, axis in ANALYTIC_SHAPES:
                for offset in SUB_VOXEL_OFFSETS:
                    mask, _, _ = rasterised(kind, axis, n_voxels, VOXEL, offset)
                    _, enclosed = surface_mesh(mask, VOXEL)
                    voxel_volume = mask.sum() * VOXEL[0] * VOXEL[1] * VOXEL[2]
                    self.assertAlmostEqual(enclosed, voxel_volume, delta=tolerance * voxel_volume,
                                           msg=f"{kind} along {'ZYX'[axis]}, {n_voxels} voxels, offset {offset}")

    def test_empty_mask_has_no_surface(self):
        self.assertIsNone(surface_mesh(np.zeros((4, 4, 4), bool), VOXEL))
        self.assertIsNone(surface_area_nm2(np.zeros((4, 4, 4), bool), VOXEL))


class ShapeTests(SimpleTestCase):
    def test_cylinder(self):
        mask = cylinder_x()
        m = measure_morphology(mask, VOXEL)
        self.assertEqual(m.length_nm, skeleton_length_nm(mask, VOXEL))    # the same skeleton as the cable length
        self.assertEqual((m.branch_points, m.endpoints), (0, 2))
        # Face to face along the axis (the skeleton itself ends in the corners of the end faces).
        self.assertAlmostEqual(m.end_to_end_nm, LENGTH, delta=0.01 * LENGTH)
        self.assertAlmostEqual(m.longest_path_nm, m.length_nm, delta=1e-6 * m.length_nm)
        self.assertAlmostEqual(m.longest_path_smoothed_nm, m.length_smoothed_nm, delta=1e-6 * m.length_nm)
        self.assertEqual(m.tortuosity, m.longest_path_smoothed_nm / m.end_to_end_nm)
        self.assertGreaterEqual(m.tortuosity, 1.0)
        self.assertLess(m.tortuosity, 1.02)
        area = 2 * math.pi * RADIUS * LENGTH + 2 * math.pi * RADIUS ** 2
        self.assertAlmostEqual(m.surface_area_nm2, area, delta=0.04 * area)
        expected = sphericity(math.pi * RADIUS ** 2 * LENGTH, area)       # 0.65
        self.assertAlmostEqual(m.sphericity, expected, delta=0.03)

    def test_sphere(self):
        radius = 300.0
        m = measure_morphology(sphere(radius), VOXEL)
        area = 4 * math.pi * radius ** 2
        self.assertAlmostEqual(m.surface_area_nm2, area, delta=0.04 * area)
        self.assertAlmostEqual(m.sphericity, 1.0, delta=0.04)
        self.assertAlmostEqual(m.width_max_nm, 2 * radius, delta=VOXEL[0])
        self.assertEqual(m.branch_points, 0)

    def test_y_branch(self):
        mask = y_shape()
        m = measure_morphology(mask, VOXEL)
        self.assertEqual((m.branch_points, m.endpoints), (1, 3))
        self.assertAlmostEqual(m.width_median_nm, 160.0, delta=VOXEL[0] / 2)
        # The longest path is two of the three arms; the ends are 120 degrees apart.
        self.assertLess(m.longest_path_nm, 0.8 * m.length_nm)
        self.assertAlmostEqual(m.end_to_end_nm, 2 * 880.0 * math.sin(math.radians(60)), delta=40.0)
        # Tortuosity is the main path only: two straight arms meeting at 120 degrees, 2 / sqrt(3).
        self.assertEqual(m.tortuosity, m.longest_path_smoothed_nm / m.end_to_end_nm)
        self.assertAlmostEqual(m.tortuosity, 2 / math.sqrt(3), delta=0.04)
        self.assertAlmostEqual(m.longest_path_smoothed_nm, 2 * 880.0, delta=0.03 * 2 * 880.0)
        self.assertLess(m.longest_path_smoothed_nm, 0.75 * m.length_smoothed_nm)

    def test_longest_path_over_a_forest(self):
        # Two pieces: an L of 30 + 40 (ends 50 apart) and a straight 60.
        vertices = np.array([[0, 0, 0], [0, 0, 30], [0, 40, 30], [9, 0, 0], [9, 0, 60], [0, 0, 15]], float)
        edges = np.array([[0, 5], [5, 1], [1, 2], [3, 4]])
        self.assertEqual(longest_path_nm(vertices, edges), (70.0, 50.0))
        self.assertEqual(longest_path_nm(vertices[:1], np.zeros((0, 2), int)), (0.0, 0.0))

    def test_empty_and_dust(self):
        self.assertEqual(measure_morphology(np.zeros((6, 6, 6), bool), VOXEL), Morphology())
        dust = np.zeros((10, 10, 10), bool)
        dust[2:5, 2:5, 2:5] = True
        m = measure_morphology(dust, VOXEL)
        self.assertEqual((m.length_nm, m.width_median_nm, m.branch_points, m.tortuosity), (0.0, None, None, None))
        self.assertGreater(m.surface_area_nm2, 0)
        row = m.row()
        self.assertEqual(tuple(row), MORPHOLOGY_FIELDS)
        self.assertEqual((row["width_mean_nm"], row["endpoints"], row["tortuosity"]), ("", "", ""))
        self.assertEqual(row["surface_area_um2"], repr(m.surface_area_nm2 / 1e6))


SEAM_TILES_X = ("0-16_0-40_0-64_s", "0-16_0-40_64-128_s")
SEAM_TILES_Z = ("0-24_0-40_0-40_s", "24-48_0-40_0-40_s")


def write_mask_tiles(directory: Path, names, mask: np.ndarray) -> None:
    """Split ``mask`` (the whole region) into the tiles ``names``, label 1 in each."""
    import tifffile

    from annotation.stitching import parse_tile_name

    for name in names:
        _, box = parse_tile_name(name)
        part = mask[tuple(slice(box[2 * a], box[2 * a + 1]) for a in range(3))]
        tifffile.imwrite(str(directory / f"{name}.tif"), part.astype(np.uint16), photometric="minisblack")


def region_cylinder(shape, axis: int, radius_nm: float, margin: int):
    """A cylinder along ``axis`` through the middle of a region of ``shape``,
    stopping ``margin`` voxels short of both ends."""
    grids = grid_nm(shape)
    others = [a for a in range(3) if a != axis]
    centre = [(shape[a] - 1) / 2 * VOXEL[a] + 3.0 for a in others]
    index = np.ogrid[:shape[0], :shape[1], :shape[2]][axis]
    return (((grids[others[0]] - centre[0]) ** 2 + (grids[others[1]] - centre[1]) ** 2 <= radius_nm ** 2)
            & (index >= margin) & (index < shape[axis] - margin))


def expected_morphology(mask: np.ndarray) -> Morphology:
    """``measure_morphology`` on the unsplit object, cropped by the per-volume rule."""
    box = ndi.find_objects(mask.astype(np.uint8))[0]
    crop = tuple(slice(max(0, s.start - CROP_PAD), min(n, s.stop + CROP_PAD)) for s, n in zip(box, mask.shape))
    return measure_morphology(mask[crop], VOXEL)


class SeamSplitTests(StitchRunMixin, SimpleTestCase):
    """A cylinder split across a seam measures exactly as the unsplit one."""

    def check(self, names, shape, axis, radius_nm):
        mask = region_cylinder(shape, axis, radius_nm, margin=4)
        tiles_dir = self.make_dir()
        write_mask_tiles(tiles_dir, names, mask)
        work = self.stitch(tiles_dir, decide_all("yes"))
        err = self.call("stitch_measure", "--work", str(work), "--voxel-size-zyx", "30", "8", "8")
        self.assertIn(f"method: {METHOD_VERSION}", err)
        self.assertEqual(json.loads((work / "measure_run.json").read_text())["method_version"], METHOD_VERSION)
        (row,) = read_rows(work / "measurements.csv")
        self.assertEqual((row["member_count"], row["touches_edge"]), ("2", "false"))
        expected = expected_morphology(mask)
        self.assertEqual({f: row[f] for f in MORPHOLOGY_FIELDS}, expected.row())
        self.assertEqual(row["skeleton_length_um"], repr(expected.length_nm / 1000.0))
        self.assertEqual((expected.branch_points, expected.endpoints), (0, 2))
        self.assertAlmostEqual(expected.width_median_nm, 2 * radius_nm, delta=VOXEL[0] / 2)
        return work, row

    def test_x_seam(self):
        self.check(SEAM_TILES_X, (16, 40, 128), 2, 100.0)

    def test_z_seam(self):
        self.check(SEAM_TILES_Z, (48, 40, 40), 0, 100.0)

    def test_object_cut_off_at_the_data_edge_keeps_that_end(self):
        # The cylinder runs out of the +X face of the second tile: that end is the data edge,
        # so it is measured with that face's voxel layer as a cut box, and still matches
        # across the seam.
        shape = (16, 40, 128)
        mask = region_cylinder(shape, 2, 100.0, margin=4)
        mask[:, :, 100:] = mask[:, :, 60:61]
        tiles_dir = self.make_dir()
        write_mask_tiles(tiles_dir, SEAM_TILES_X, mask)
        work = self.stitch(tiles_dir, decide_all("yes"))
        self.call("stitch_measure", "--work", str(work), "--voxel-size-zyx", "30", "8", "8")
        (row,) = read_rows(work / "measurements.csv")
        self.assertEqual((row["touches_edge"], row["edge_faces"]), ("true", f"{SEAM_TILES_X[1]}:+x"))
        box = ndi.find_objects(mask.astype(np.uint8))[0]
        crop = tuple(slice(max(0, s.start - CROP_PAD), min(n, s.stop + CROP_PAD)) for s, n in zip(box, shape))
        layer = (-crop[0].start, 16 - crop[0].start, -crop[1].start, 40 - crop[1].start,
                 127 - crop[2].start, 128 - crop[2].start)
        expected = measure_morphology(mask[crop], VOXEL, cut_boxes=[layer])
        self.assertEqual({f: row[f] for f in MORPHOLOGY_FIELDS}, expected.row())
        self.assertNotEqual(expected.row(), measure_morphology(mask[crop], VOXEL).row())

    def test_object_cut_at_a_tile_face_with_no_neighbour(self):
        # The missing-slab case: tiles at z 0-16 (two, split in X) and z 32-48, nothing at
        # z 16-32. A body lying flat against the +z face of the two lower tiles is cut there
        # (edge faces on both tiles) but its crop runs two voxels into the empty slab, so it
        # touches no face of its array: no padding is needed, kimimaro's border handling never
        # sees it, and the skeleton runs its whole length. It is the unsplit crop's skeleton.
        from annotation.measurements import touches_array_face

        names = (*SEAM_TILES_X, "32-48_0-40_0-64_s")
        shape = (48, 40, 128)
        z, y, x = grid_nm(shape)
        centre_z, centre_y = 15 * VOXEL[0], (shape[1] - 1) / 2 * VOXEL[1] + 3.0
        mask = ((z - centre_z) ** 2 + (y - centre_y) ** 2 <= 100.0 ** 2) & (x >= 4 * VOXEL[2]) & (x < 124 * VOXEL[2])
        mask[16:] = False                      # cut at the face: the slab above has no tile
        tiles_dir = self.make_dir()
        write_mask_tiles(tiles_dir, names, mask)
        work = self.stitch(tiles_dir, decide_all("yes"))
        self.call("stitch_measure", "--work", str(work), "--voxel-size-zyx", "30", "8", "8")
        (row,) = read_rows(work / "measurements.csv")
        self.assertEqual((row["member_count"], row["touches_edge"]), ("2", "true"))
        self.assertEqual(row["edge_faces"], f"{names[0]}:+z;{names[1]}:+z")
        box = ndi.find_objects(mask.astype(np.uint8))[0]
        crop = tuple(slice(max(0, s.start - CROP_PAD), min(n, s.stop + CROP_PAD)) for s, n in zip(box, shape))
        self.assertEqual(crop[0].stop, 18)     # into the missing slab
        self.assertFalse(touches_array_face(mask[crop]))
        top = 16 - crop[0].start               # the cut layer, in crop coordinates
        layers = [(top - 1, top, -crop[1].start, 40 - crop[1].start, -crop[2].start, 64 - crop[2].start),
                  (top - 1, top, -crop[1].start, 40 - crop[1].start, 64 - crop[2].start, 128 - crop[2].start)]
        expected = measure_morphology(mask[crop], VOXEL, cut_boxes=layers)
        self.assertEqual({f: row[f] for f in MORPHOLOGY_FIELDS}, expected.row())
        self.assertEqual(row["skeleton_length_um"], repr(expected.length_nm / 1000.0))
        # Covered end to end: the body is 120 voxels (960 nm) long in X.
        vertices = np.asarray(skeletonize_mask(mask[crop], VOXEL).vertices, float)
        self.assertGreater(vertices[:, 2].max() - vertices[:, 2].min(), 0.9 * 960.0)

    def test_unmerged_halves_differ_from_the_whole(self):
        mask = region_cylinder((16, 40, 128), 2, 100.0, margin=4)
        tiles_dir = self.make_dir()
        write_mask_tiles(tiles_dir, SEAM_TILES_X, mask)
        work = self.stitch(tiles_dir, decide_all("no"))
        self.call("stitch_measure", "--work", str(work), "--voxel-size-zyx", "30", "8", "8")
        rows = read_rows(work / "measurements.csv")
        whole = expected_morphology(mask)
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertLess(float(row["end_to_end_um"]), 0.6 * whole.end_to_end_nm / 1000.0)
            self.assertAlmostEqual(float(row["width_median_nm"]), whole.width_median_nm, delta=VOXEL[0] / 2)

    def test_crop_limit_leaves_morphology_empty(self):
        mask = region_cylinder((16, 40, 128), 2, 100.0, margin=4)
        tiles_dir = self.make_dir()
        write_mask_tiles(tiles_dir, SEAM_TILES_X, mask)
        work = self.stitch(tiles_dir, decide_all("yes"))
        self.call("stitch_measure", "--work", str(work), "--voxel-size-zyx", "30", "8", "8",
                  "--max-crop-voxels", "1000")
        (row,) = read_rows(work / "measurements.csv")
        self.assertEqual(row["skipped_reason"], "crop_limit")
        self.assertEqual({row[f] for f in MORPHOLOGY_FIELDS}, {""})

    def test_measurements_columns(self):
        fields = stitching_measure.MEASUREMENTS_FIELDS
        self.assertEqual(fields[-len(MORPHOLOGY_FIELDS):], MORPHOLOGY_FIELDS)
        self.assertEqual(fields.index("center_x_nm") + 1, len(fields) - len(MORPHOLOGY_FIELDS))


class DeliveryColumnTests(SimpleTestCase):
    def test_delivery_format_7_column_order(self):
        # Format 3 added surface_volume_um3 at the end of the morphology columns, before the raw lengths.
        # Format 4 changes no column, only what length_status and the lengths hold without a skeleton.
        # Format 5 changes no column either, only what the mean, median and minimum width mean.
        # Format 6 adds the three columns about pieces, before the raw lengths.
        # Format 7 adds the two not-core flags and the length note, before the raw lengths.
        self.assertEqual(stitching_deliver.DELIVERY_FORMAT_VERSION, 7)
        self.assertEqual(stitching_deliver.MITO_FIELDS, (
            *ORIGINAL_MITO_FIELDS,
            "width_mean_nm", "width_median_nm", "width_min_nm", "width_max_nm", "branch_points", "endpoints",
            "longest_path_um", "end_to_end_um", "tortuosity", "surface_area_um2", "sphericity", "short_object",
            "length_method", "surface_volume_um3", "n_pieces", "outside_largest_frac", "fragmented",
            "stops_at_tile_border", "too_small", "length_note", "length_note_reason",
            "length_raw_um", "longest_path_raw_um"))

    MEASURED = {"object_id": "5", "volume_um3": "0.1", "skeleton_length_um": "1.5", "skipped_reason": "",
                "touches_edge": "false", "crosses_region_boundary": "false", "unproofread_tiles": "0",
                "unresolved_contacts": "0", "tiles": "t", "region_voxels": "10", "frac_in_region": "1.0",
                **dict.fromkeys(stitching_measure.BBOX_FIELDS, "0"),
                **dict.fromkeys(stitching_measure.CENTER_FIELDS, "0.0")}

    def test_measurements_without_the_corrected_length_are_refused(self):
        # length_um is the corrected length now, so a measurements.csv written before it existed
        # cannot be delivered (it used to deliver with the morphology columns empty).
        with self.assertRaisesMessage(stitching_deliver.StitchingError, "Rerun stitch_measure"):
            stitching_deliver.mito_row(self.MEASURED, 1920.0)
        # A skipped object has no length of either kind and still delivers.
        row, _ = stitching_deliver.mito_row({**self.MEASURED, "skeleton_length_um": "",
                                             "skipped_reason": "crop_limit"}, 1920.0)
        self.assertEqual((row["length_status"], row["length_um"], row["length_raw_um"]),
                         ("skipped_too_large", "", ""))

    def test_corrected_lengths_are_primary_and_raw_ones_last(self):
        measured = {**self.MEASURED, **dict.fromkeys(MORPHOLOGY_FIELDS, ""), "length_smoothed_um": "1.1",
                    "longest_path_smoothed_um": "0.9", "longest_path_um": "1.2", "length_method": "skeleton",
                    "n_pieces": "3", "outside_largest_frac": "0.06", "fragmented": "true"}
        row, _ = stitching_deliver.mito_row(measured, 1920.0)
        self.assertEqual(tuple(row), stitching_deliver.MITO_FIELDS)
        self.assertEqual((row["length_um"], row["longest_path_um"], row["length_raw_um"], row["longest_path_raw_um"]),
                         ("1.1", "0.9", "1.5", "1.2"))
        self.assertEqual(row["core"], "true")        # being fragmented does not change core
        self.assertEqual((row["n_pieces"], row["outside_largest_frac"], row["fragmented"]), ("3", "0.06", "true"))
        summary = stitching_deliver.summarise([row], [{n: False for n in stitching_deliver.NOT_CORE_REASONS}])
        self.assertEqual((summary["length_um_median"], summary["length_raw_um_median"]), ("1.1", "1.5"))
        # No skeleton (every piece under the dust size): measurements.csv has both lengths 0 and
        # length_method empty; format 4 delivers it as no_skeleton with both lengths empty.
        dust, _ = stitching_deliver.mito_row(self.DUST, 1920.0)
        self.assertEqual((dust["length_status"], dust["length_um"], dust["length_raw_um"], dust["length_method"]),
                         ("no_skeleton", "", "", ""))
        row = {**row, "length_method": "", "short_object": ""}
        summary = stitching_deliver.summarise([row], [{n: False for n in stitching_deliver.NOT_CORE_REASONS}])
        self.assertEqual((row["short_object"], summary["short_object"]), ("", 0))
        self.assertEqual(stitching_deliver.summarise([{**row, "short_object": "true"}, row],
                                                     [{n: False for n in stitching_deliver.NOT_CORE_REASONS}] * 2)
                         ["short_object"], 1)
        self.assertEqual((row["length_method"], summary["length_method_skeleton"],
                          summary["length_method_centre_curve"]), ("", 0, 0))
        counted = stitching_deliver.summarise(
            [{**row, "length_method": "skeleton"}, {**row, "length_method": "centre_curve"},
             {**row, "length_method": "wavefront", "fragmented": "false"}, row],
            [{n: False for n in stitching_deliver.NOT_CORE_REASONS}] * 4)
        self.assertEqual((counted["length_method_skeleton"], counted["length_method_centre_curve"],
                          counted["length_method_wavefront"], counted["fragmented"]), (1, 1, 1, 3))

    DUST = {**MEASURED, **dict.fromkeys(MORPHOLOGY_FIELDS, ""), "skeleton_length_um": "0.0",
            "length_smoothed_um": "0.0", "surface_area_um2": "0.05", "surface_volume_um3": "0.004",
            "sphericity": "0.9", "n_pieces": "2", "outside_largest_frac": "0.4", "fragmented": "true"}

    def test_object_without_a_skeleton_is_no_skeleton(self):
        dust, flags = stitching_deliver.mito_row(self.DUST, 1920.0)
        self.assertEqual(tuple(dust), stitching_deliver.MITO_FIELDS)
        self.assertEqual((dust["length_status"], dust["length_um"], dust["length_raw_um"], dust["longest_path_um"],
                          dust["longest_path_raw_um"], dust["length_method"]), ("no_skeleton", "", "", "", "", ""))
        # Everything that does not need a skeleton is still delivered.
        self.assertEqual((dust["volume_um3"], dust["surface_area_um2"], dust["surface_volume_um3"], dust["sphericity"],
                          dust["core"]), ("0.1", "0.05", "0.004", "0.9", "true"))
        measured = {**self.DUST, "skeleton_length_um": "1.5", "length_smoothed_um": "1.1", "length_method": "skeleton"}
        row, row_flags = stitching_deliver.mito_row(measured, 1920.0)
        self.assertEqual(row["length_status"], "measured")
        # The dust object is left out of the length statistics and counted on its own.
        summary = stitching_deliver.summarise([row, dust, dust], [row_flags, flags, flags])
        self.assertEqual((summary["objects"], summary["length_measured"], summary["length_no_skeleton"],
                          summary["length_skipped_too_large"]), (3, 1, 2, 0))
        self.assertEqual((summary["length_um_median"], summary["length_um_max"], summary["length_raw_um_median"],
                          summary["length_raw_um_max"]), ("1.1", "1.1", "1.5", "1.5"))
        self.assertEqual(summary["volume_um3_median"], "0.1")      # still in the volume statistics
        only_dust = stitching_deliver.summarise([dust], [flags])
        self.assertEqual((only_dust["length_measured"], only_dust["length_no_skeleton"], only_dust["length_um_median"],
                          only_dust["length_raw_um_max"]), (0, 1, "", ""))
        self.assertIsNone(stitching_deliver.raw_length_excess([dust]))

    def test_border_stop_size_and_note_columns(self):
        measured = {**self.DUST, "skeleton_length_um": "1.5", "length_smoothed_um": "1.1", "length_method": "skeleton",
                    "voxel_count": "50"}

        def flagged(stops_at_border=False, **options):
            row, flags = stitching_deliver.mito_row(measured, 1920.0, stops_at_border=stops_at_border, **options)
            self.assertEqual(tuple(row), stitching_deliver.MITO_FIELDS)
            self.assertEqual(tuple(flags), stitching_deliver.NOT_CORE_REASONS)
            return row, (row["stops_at_tile_border"], row["too_small"], row["core"], row["not_core_reasons"])

        self.assertEqual(flagged()[1], ("false", "false", "true", ""))
        self.assertEqual(flagged(stops_at_border=True)[1], ("true", "false", "false", "stops_at_tile_border"))
        self.assertEqual(flagged(min_voxels=50)[1], ("false", "false", "true", ""))       # not fewer than N
        self.assertEqual(flagged(min_voxels=51, stops_at_border=True)[1],
                         ("true", "true", "false", "stops_at_tile_border;too_small"))
        # Borders not checked (one volume): empty, not false, and still core.
        self.assertEqual(flagged(stops_at_border=None)[1], ("", "false", "true", ""))
        plain, _ = flagged()
        noted, flags = flagged(note={"length_note": "too_short", "reason": "misses a tip"})
        self.assertEqual(flags, ("false", "false", "true", ""))        # a note does not affect core
        self.assertEqual({k: v for k, v in noted.items() if plain[k] != v},
                         {"length_note": "too_short", "length_note_reason": "misses a tip"})
        no_reasons = {n: False for n in stitching_deliver.NOT_CORE_REASONS}
        longer = {**plain, "length_um": "3.0", "length_raw_um": "4.0"}
        summary = stitching_deliver.summarise([plain, {**longer, "length_note": "too_long"}], [no_reasons] * 2)
        self.assertEqual([summary[f"length_{k}"] for k in ("um_median", "um_p90", "um_max", "raw_um_median",
                                                            "raw_um_p90", "raw_um_max")],
                         ["1.1"] * 3 + ["1.5"] * 3)
        self.assertEqual((summary["objects"], summary["length_measured"], summary["length_noted"],
                          summary["length_used"]), (2, 2, 1, 1))
        for rows, flags in (([plain], [no_reasons]), ([], [])):
            self.assertEqual(stitching_deliver.summarise(rows, flags)["stops_at_tile_border"], 0)
            self.assertEqual(stitching_deliver.summarise(rows, flags, borders_checked=False)["stops_at_tile_border"],
                             "")
        self.assertEqual(stitching_deliver.summarise([noted], [no_reasons])["length_um_max"], "")

    def test_measurements_without_length_method_are_refused(self):
        # Without the column, an object with no skeleton cannot be told apart from a measured one.
        old = {k: v for k, v in self.DUST.items() if k != "length_method"}
        with self.assertRaisesMessage(stitching_deliver.StitchingError, "no length_method column"):
            stitching_deliver.mito_row(old, 1920.0)

    def test_measurements_without_the_piece_columns_are_refused(self):
        # A run that recorded no method version is told apart by the missing columns.
        old = {k: v for k, v in self.DUST.items() if k not in ("n_pieces", "outside_largest_frac", "fragmented")}
        with self.assertRaisesMessage(stitching_deliver.StitchingError, "has no n_pieces"):
            stitching_deliver.mito_row(old, 1920.0)

    def test_raw_length_excess_comes_from_the_rows(self):
        def row(raw, corrected, status="measured"):
            return {"length_raw_um": raw, "length_um": corrected, "length_status": status}

        rows = [row("1.3", "1.0"), row("2.4", "2.0"), row("1.5", "1.0"), row("", "", "no_skeleton"),
                row("", "", "skipped_too_large")]
        median, low, high = stitching_deliver.raw_length_excess(rows)
        self.assertAlmostEqual(median, 30.0)
        self.assertAlmostEqual(low, np.percentile([30.0, 20.0, 50.0], 10))
        self.assertAlmostEqual(high, np.percentile([30.0, 20.0, 50.0], 90))
        self.assertIsNone(stitching_deliver.raw_length_excess([row("", "", "no_skeleton"),
                                                               row("", "", "skipped_too_large")]))
        self.assertIn("(most objects -2 to 40 %", stitching_deliver.raw_length_sentence((30.0, -2.0, 40.0)))
        self.assertIn("reads a median 30 % longer than the corrected length",
                      "\n".join(stitching_deliver.readme_changes_lines((30.0, 20.0, 50.0))))

    def test_summary_metrics_only_grow_at_the_end(self):
        self.assertEqual(stitching_deliver.SUMMARY_METRICS[:14], (
            "objects", "multi_tile", "length_measured", "length_skipped_too_large", "cut_off_at_data_edge",
            "crosses_region_boundary", "touches_unproofread_tile", "unresolved_contacts", "volume_um3_median",
            "volume_um3_p90", "volume_um3_max", "length_um_median", "length_um_p90", "length_um_max"))
        self.assertEqual(stitching_deliver.SUMMARY_METRICS[14:], (
            "length_raw_um_median", "length_raw_um_p90", "length_raw_um_max", "short_object",
            "length_method_skeleton", "length_method_centre_curve", "length_no_skeleton",
            "length_method_wavefront", "fragmented", "stops_at_tile_border", "too_small", "length_noted",
            "length_used"))
        self.assertEqual(MORPHOLOGY_FIELDS[-8:], (
            "length_smoothed_um", "longest_path_smoothed_um", "short_object", "length_method", "surface_volume_um3",
            "n_pieces", "outside_largest_frac", "fragmented"))

    def test_readme_documents_every_morphology_column(self):
        docs = stitching_deliver._column_docs(VOXEL)
        self.assertEqual(tuple(docs), stitching_deliver.MITO_FIELDS)
        text = "\n".join(stitching_deliver.readme_length_lines("Crop sentence.", 1000))
        self.assertIn("## How width and shape are measured", text)
        self.assertIn("**Use `length_um`.** On test shapes of known length it is within about 3 %, up to 5-6 % "
                      "short on tight bends or rough shapes. `length_raw_um` is kept only for comparison with "
                      "earlier deliveries; no object in this delivery has a measured length", text)
        figure = "\n".join(stitching_deliver.readme_length_lines("Crop sentence.", 1000, excess=(33.4, 19.6, 50.2)))
        self.assertIn("`length_raw_um` is kept only for comparison with earlier deliveries; on this dataset it reads "
                      "a median 33 % longer than `length_um` (most objects 20-50 %: the 10th to 90th percentile",
                      figure)
        self.assertIn("**Objects without a skeleton.**", text)
        self.assertNotIn("compare the two", text + "".join(docs.values()))
        self.assertNotIn("length_smoothed_um", text + "".join(docs.values()))
        changes = "\n".join(stitching_deliver.readme_changes_lines())
        self.assertIn("## Changes from the previous delivery", changes)
        self.assertIn("This is delivery format 7 (measurement method `morphology/9`).", changes)
        self.assertIn("**Objects without a skeleton have `length_status` = `no_skeleton`.**", changes)
        self.assertIn("**If you filtered on `length_status` = `measured` to mean every valid object**", changes)
        self.assertIn("**`width_mean_nm`, `width_median_nm` and `width_min_nm` changed. Do not use their values from "
                      "earlier deliveries.**", changes)
        self.assertIn("**Only the largest connected piece is measured.**", changes)
        self.assertIn("**No measurement changed.**", changes)
        self.assertLess(changes.index("**New columns `length_note`"), changes.index("In format 6:"))
        self.assertLess(changes.index("In format 6:"), changes.index("Do not mix `length_um`"))
        self.assertLess(changes.index("Do not mix `length_um`"), changes.index("In format 5:"))
        self.assertLess(changes.index("In format 5:"), changes.index("Do not use their values"))
        self.assertIn("**When another line is used (`wavefront`).**", text)
        self.assertIn("describe the largest piece only", docs["n_pieces"])
        self.assertIn("two mitochondria under one ID", docs["fragmented"])
        self.assertIn("In format 4:", changes)
        self.assertIn("In format 3:", changes)
        # Format 3 did leave the widths alone; next to format 5 that has to say so.
        self.assertIn("volumes did not change. (That is about format 3 only: three of the width columns changed "
                      "later, in format 5.)", changes)
        self.assertLess(changes.index("Do not use their values"), changes.index("In format 4"))
        self.assertIn("the thin dimension", docs["width_mean_nm"] + text)
        self.assertIn("**Surface area and sphericity changed.**", changes)
        self.assertIn("objects under about 2,000 voxels now have a median 5-13 % larger `surface_area_um2`", changes)
        self.assertIn("**New column `surface_volume_um3`**", changes)
        self.assertIn("In format 2:", changes)
        self.assertIn("**Lengths were corrected, and became shorter.**", changes)
        self.assertIn("**Ends.**", text)
        self.assertIn("**Skeleton or centre curve (`length_method`).**", text)
        self.assertIn("less path is left between them than 100 nm or the largest radius", text)
        self.assertIn("`tortuosity` their ratio", text)
        self.assertIn("is not extended", text)
        self.assertIn("Euclidean distance", text)

    def test_readme_defines_sphericity_from_the_surface_volume(self):
        docs = stitching_deliver._column_docs(VOXEL)
        text = "\n".join(stitching_deliver.readme_length_lines("Crop sentence.", 1000))
        for where in (docs["sphericity"], text):
            self.assertIn("surface_volume_um3", where)
            self.assertIn("**not**", where)
            self.assertIn("recomputing it from `volume_um3` will not reproduce", where)
        self.assertIn("`volume_um3` is still the voxel-count volume and is the one to use for volume.", text)
        self.assertIn("For the mitochondrion's volume use `volume_um3`", docs["surface_volume_um3"])
        self.assertIn("Gaussian of 16 nm, the same physical width along every axis", text)
        self.assertIn("cut at the level that keeps the object's voxel count", text)
        self.assertNotIn(" voxel). Without smoothing", text)        # the morphology/6 wording

    def test_measurements_with_an_older_method_are_refused(self):
        for old in ("morphology/7", "morphology/8"):
            with self.assertRaisesMessage(stitching_deliver.StitchingError, f"measured with {old}"):
                stitching_deliver.check_method_version({"method_version": f"{old} (length: ...)"})
        stitching_deliver.check_method_version({"method_version": METHOD_VERSION})
        stitching_deliver.check_method_version({})

    def test_measurements_without_the_surface_volume_are_refused(self):
        # A measurements.csv written before surface_volume_um3 has an area whose sphericity the
        # delivery could not reproduce; like one without the corrected length, it must be rerun.
        measured = {**self.MEASURED, **dict.fromkeys(MORPHOLOGY_FIELDS, ""), "length_smoothed_um": "1.1",
                    "surface_area_um2": "0.5", "sphericity": "0.8", "n_pieces": "1"}
        with self.assertRaisesMessage(stitching_deliver.StitchingError, "surface_volume_um3"):
            stitching_deliver.mito_row(measured, 1920.0)
        row, _ = stitching_deliver.mito_row({**measured, "surface_volume_um3": "0.03"}, 1920.0)
        self.assertEqual((row["surface_area_um2"], row["surface_volume_um3"]), ("0.5", "0.03"))
        # A skipped object has neither, and still delivers.
        row, _ = stitching_deliver.mito_row({**self.MEASURED, **dict.fromkeys(MORPHOLOGY_FIELDS, ""),
                                             "skeleton_length_um": "", "skipped_reason": "crop_limit"}, 1920.0)
        self.assertEqual((row["surface_area_um2"], row["surface_volume_um3"], row["sphericity"]), ("", "", ""))

    def test_delivered_sphericity_is_reproducible_from_delivered_columns(self):
        # The delivered sphericity is exactly pi^(1/3) (6 V)^(2/3) / A of the delivered
        # surface_volume_um3 and surface_area_um2 (to rounding), never above 1, from 200 to 200,000
        # voxels. From volume_um3 instead it does not reproduce, and small objects read above 1.
        from_voxel_volume = []
        for n_voxels in (200, 500, 2_000, 10_000, 50_000, 200_000):
            for kind, axis in ANALYTIC_SHAPES:
                mask, _, _ = rasterised(kind, axis, n_voxels, VOXEL, (0.37, 0.21, 0.43))
                voxel_nm3 = VOXEL[0] * VOXEL[1] * VOXEL[2]
                volume_um3 = repr(int(mask.sum()) * voxel_nm3 / 1e9)
                m = measure_morphology(mask, VOXEL)
                row, _ = stitching_deliver.mito_row({**self.MEASURED, "volume_um3": volume_um3,
                                                     "skeleton_length_um": repr(m.length_nm / 1000.0),
                                                     **m.row()}, voxel_nm3)
                name = f"{kind} along {'ZYX'[axis]}, {n_voxels} voxels"
                area_nm2 = float(row["surface_area_um2"]) * 1e6
                recomputed = sphericity(float(row["surface_volume_um3"]) * 1e9, area_nm2)
                self.assertAlmostEqual(recomputed, float(row["sphericity"]), delta=1e-12, msg=name)
                self.assertLessEqual(recomputed, 1.0, name)
                from_voxel_volume.append(sphericity(float(row["volume_um3"]) * 1e9, area_nm2) / recomputed)
        self.assertGreater(max(abs(r - 1) for r in from_voxel_volume), 0.05)


@skipUnless(ts is not None, "tensorstore is not installed")
class MeasureVolumeMorphologyTests(SimpleTestCase):
    def test_volume_rows_match_the_unsplit_mask(self):
        root = Path(tempfile.mkdtemp(prefix="mito-morph-"))
        self.addCleanup(shutil.rmtree, root, True)
        self.addCleanup(slice_io.clear_caches)
        shape = (16, 40, 128)
        cylinder = region_cylinder(shape, 2, 100.0, margin=4)
        labels = np.zeros(shape, np.uint32)
        labels[cylinder] = 9
        labels[1:3, 1:4, 1:4] = 4                      # dust: no skeleton
        write_precomputed(root / "labels", labels, offset=(5, 6, 7), chunk=[32, 16, 8])
        from annotation.volume_measure import run_measure_volume

        logs = []
        result = run_measure_volume(root / "labels", root / "work", VOXEL, log=logs.append)
        rows = {int(r["mito_id"]): r for r in read_rows(result.out / "mitochondria.csv")}
        self.assertEqual(list(next(iter(rows.values()))), list(stitching_deliver.MITO_FIELDS))
        expected = expected_morphology(cylinder)
        measured = expected.row()
        self.assertEqual({f: rows[9][f] for f in stitching_deliver.DELIVERED_MORPHOLOGY},
                         {f: measured[stitching_deliver.CORRECTED_LENGTHS.get(f, f)]
                          for f in stitching_deliver.DELIVERED_MORPHOLOGY})
        self.assertEqual(rows[9]["length_um"], repr(expected.length_smoothed_nm / 1000.0))
        self.assertEqual(rows[9]["length_raw_um"], repr(expected.length_nm / 1000.0))
        self.assertEqual(rows[9]["longest_path_raw_um"], measured["longest_path_um"])
        self.assertEqual(rows[4]["width_median_nm"], "")
        self.assertNotEqual(rows[4]["surface_area_um2"], "")
        self.assertIn("How width and shape are measured", (result.out / "README.md").read_text())
        self.assertIn(f"- Method version: `{METHOD_VERSION}`.", (result.out / "README.md").read_text())
        self.assertIn("- Delivery format version: 7.", (result.out / "README.md").read_text())
        # Label 4 has no skeleton (delivery format 4: no_skeleton, no length).
        self.assertEqual((rows[4]["length_status"], rows[4]["length_um"], rows[4]["length_raw_um"]),
                         ("no_skeleton", "", ""))
        self.assertTrue(METHOD_VERSION.startswith("morphology/9 "))
        # The enclosed volume is delivered wherever there is a surface area, also without a skeleton.
        self.assertEqual(rows[9]["surface_volume_um3"], repr(expected.surface_volume_nm3 / 1e9))
        self.assertNotEqual(rows[4]["surface_volume_um3"], "")
        for row in rows.values():
            self.assertEqual(row["surface_volume_um3"] == "", row["surface_area_um2"] == "")
        self.assertIn("## Changes from the previous delivery", (result.out / "README.md").read_text())
        self.assertEqual(result.run["method_version"], METHOD_VERSION)
        self.assertIn(f"method: {METHOD_VERSION}", logs)
        self.assertEqual(result.run["teasar_const_nm"], 500.0)
        self.assertIn("TEASAR const used: 500 nm", logs)
        self.assertNotIn("This run used TEASAR const", (result.out / "README.md").read_text())
        # The resolution used is always reported (the metadata here is wrong on purpose).
        self.assertTrue(any("voxel size" in line for line in logs))
