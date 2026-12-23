"""The corrected line on wide, flat, hooked, ring-shaped and fragmented objects.

Every shape is an analytic solid of known length on (30, 8, 8) nm voxels, turned to directions
that do not follow the grid. ``SHAPES`` holds ``(mask, true length in nm)`` per case; the table in
docs/engineering/stitching.md ("Lines that turn back") is these shapes before and after.
"""

import math
import tempfile
from functools import lru_cache
from pathlib import Path

import numpy as np
import tifffile
from django.test import SimpleTestCase
from scipy.spatial import cKDTree
from scipy.spatial.transform import Rotation

from annotation import stitching_length_review as review
from annotation.measurements import measure_label_volume
from annotation.morphology import (
    CONNECTED,
    METHOD_WAVEFRONT,
    cable_nm,
    largest_piece,
    length_outside_nm,
    measure_morphology,
    trace_length,
)
from annotation.visualization import slice_io
from annotation.wavefront import distance_inside, path_length_nm, span

VOXEL = np.array([30.0, 8.0, 8.0])     # (Z, Y, X) nm
OFFSET = np.array([7.0, 3.0, 2.0])
TURNS = {"on the grid": (0, 0, 0), "turned 1": (35, 50, 20), "turned 2": (70, 25, 110), "turned 3": (15, 80, 60)}


def solid(test, half_extent, angles):
    """The voxels whose centre, turned back by ``angles``, satisfies ``test`` ((n, 3) nm to bool)."""
    turn = Rotation.from_euler("zyx", angles, degrees=True).as_matrix()
    reach = np.ceil(np.linalg.norm(half_extent) / VOXEL).astype(int) + 3
    axes = [(np.arange(2 * n + 1) - n) * v - o for n, v, o in zip(reach, VOXEL, OFFSET)]
    points = np.stack(np.meshgrid(*axes, indexing="ij"), axis=-1).reshape(-1, 3)
    mask = test(points @ turn).reshape([len(a) for a in axes])
    index = np.argwhere(mask)
    low, high = index.min(axis=0), index.max(axis=0) + 1
    return np.pad(mask[tuple(slice(a, b) for a, b in zip(low, high))], 2)


def near(curve, radius):
    tree = cKDTree(curve)
    return lambda points: tree.query(points, distance_upper_bound=radius)[0] < radius


def bend(radius, degrees):
    t = np.radians(np.linspace(0.0, degrees, 2000))
    return np.stack([0 * t, radius * np.sin(t), radius * np.cos(t)], axis=1)


def tube_case(curve, radius, angles, closed=False):
    curve = curve - (curve.max(axis=0) + curve.min(axis=0)) / 2
    return (solid(near(curve, radius), np.abs(curve).max(axis=0) + radius, angles),
            path_length_nm(curve) + (0.0 if closed else 2 * radius))


def ellipsoid(diameters, angles):
    half = np.asarray(diameters, float) / 2
    return solid(lambda p: ((p / half) ** 2).sum(axis=1) < 1, half, angles), float(max(diameters))


def narrow_hook(angles, gap=40.0, radius=100.0, leg=500.0):
    turn, straight = bend(radius + gap / 2, 180.0), np.linspace(0.0, leg, 500)[:, None] * [0.0, 1.0, 0.0]
    return tube_case(np.vstack([(turn[0] - straight)[::-1], turn, turn[-1] - straight]), radius, angles)


def ring_with_tail(angles, radius=80.0, tail=600.0):
    ring = bend(300.0, 360.0)
    out = ring[0] + np.linspace(0.0, tail, 800)[:, None] * [0.0, 0.0, 1.0]
    mask, _ = tube_case(np.vstack([ring, out]), radius, angles)
    return mask, 2 * math.pi * 300.0 + tail + radius


def y_case(angles, radius=80.0, arm=800.0):
    arms = [np.linspace(0.0, arm, 800)[:, None] * [0.0, math.sin(a), math.cos(a)]
            for a in np.radians([90.0, 210.0, 330.0])]
    return solid(near(np.vstack(arms), radius), np.array([radius, arm + radius, arm + radius]), angles), \
        3 * (arm + radius)


def knobbly_blob(angles):
    """A flat body 1000 nm long with three knobs close together at one end, each a place where the
    skeleton can end; the middle one reaches 40 nm past the body."""
    half = np.array([120.0, 300.0, 500.0])
    knobs = np.array([[0.0, y, 430.0] for y in (-150.0, 0.0, 150.0)])

    def test(p):
        return ((p / half) ** 2).sum(axis=1) < 1, *[((p - k) ** 2).sum(axis=1) < 110.0 ** 2 for k in knobs]
    return solid(lambda p: np.any(test(p), axis=0), np.array([120.0, 300.0, 560.0]), angles), 1040.0


def capsule(angles, width=240.0, aspect=4.0):
    straight = width * (aspect - 1)
    return tube_case(np.linspace(0.0, straight, 600)[:, None] * [0.0, 0.0, 1.0], width / 2, angles)


SHAPES = {
    "wide flat disc": lambda a: ellipsoid((180.0, 800.0, 800.0), a),
    "flat oval": lambda a: ellipsoid((180.0, 600.0, 900.0), a),
    "thick blob": lambda a: ellipsoid((400.0, 420.0, 500.0), a),
    "capsule": capsule,
    "hook, 40 nm gap": narrow_hook,
    "C shape": lambda a: tube_case(bend(250.0, 240.0), 75.0, a),
    "closed ring": lambda a: tube_case(bend(300.0, 360.0), 100.0, a, closed=True),
    "ring with a tail": ring_with_tail,
    "Y shape": y_case,
    "blob with three knobs": knobbly_blob,
}
# How far the corrected length may be from the truth in the worst of the four directions, and how
# much the longest of the four mirrored copies may exceed the shortest. Before morphology/9 the disc
# read up to 20 % long, the oval 45 %, and the ring with a tail 26 % short.
LIMITS = {"wide flat disc": (0.05, 1.05), "flat oval": (0.10, 1.05), "thick blob": (0.03, 1.02),
          "capsule": (0.03, 1.03), "hook, 40 nm gap": (0.06, 1.02), "C shape": (0.04, 1.02),
          "closed ring": (0.03, 1.02), "ring with a tail": (0.03, 1.02), "Y shape": (0.02, 1.02),
          "blob with three knobs": (0.13, 1.12)}


@lru_cache(maxsize=None)
def case(name, turn):
    return SHAPES[name](TURNS[turn])


@lru_cache(maxsize=None)
def trace_of(name, turn, flip=()):
    mask, _ = case(name, turn)
    return trace_length(np.flip(mask, flip) if flip else mask, VOXEL)


def length_of(trace):
    return cable_nm(trace.final, trace.final_edges)


class KnownLengthTests(SimpleTestCase):
    def test_length_is_the_true_one_in_every_direction(self):
        for name, (limit, _) in LIMITS.items():
            for turn in TURNS:
                with self.subTest(shape=name, turn=turn):
                    true = case(name, turn)[1]
                    self.assertAlmostEqual(length_of(trace_of(name, turn)) / true, 1.0, delta=limit)

    def test_a_mirrored_object_has_the_same_length(self):
        # The lengths of a turned object and its mirror images are one length. Measured on each; no averaging.
        for name, (_, limit) in LIMITS.items():
            with self.subTest(shape=name):
                lengths = [length_of(trace_of(name, "turned 3", flip)) for flip in ((), (0,), (1,), (2,))]
                self.assertLessEqual(max(lengths) / min(lengths), limit)

    def test_no_line_leaves_its_object(self):
        for name in SHAPES:
            for turn in TURNS:
                with self.subTest(shape=name, turn=turn):
                    trace = trace_of(name, turn)
                    ends = trace.final[trace.final_edges]
                    outside = length_outside_nm(case(name, turn)[0], VOXEL, ends[:, 0], ends[:, 1])
                    self.assertLessEqual(outside, VOXEL.min())

    def test_a_line_does_not_jump_a_gap(self):
        # A hook's tip faces its shaft across 40 nm: the ray that ends the line used to take the far side's exit.
        for turn in TURNS:
            trace = trace_of("hook, 40 nm gap", turn)
            self.assertGreater(np.linalg.norm(trace.final[trace.main[0]] - trace.final[trace.main[-1]]), 150.0)


class RingTests(SimpleTestCase):
    def test_closed_ring_counts_once_round_and_has_no_ends(self):
        mask, true = case("closed ring", "turned 1")
        m = measure_morphology(mask, VOXEL)
        self.assertEqual(m.length_method, METHOD_WAVEFRONT)
        self.assertAlmostEqual(m.length_smoothed_nm / true, 1.0, delta=0.03)
        self.assertAlmostEqual(m.longest_path_smoothed_nm, m.length_smoothed_nm, places=6)
        self.assertEqual((m.end_to_end_nm, m.tortuosity), (None, None))
        self.assertAlmostEqual(m.width_mean_nm / 200.0, 1.0, delta=0.06)

    def test_a_small_hole_does_not_make_a_ring(self):
        # "Has a hole" is not the test: this body is a disc with a pinhole. The line goes from edge to
        # edge with a detour round the hole (685 nm; it read 1,497 before morphology/9).
        mask, true = ellipsoid((180.0, 600.0, 600.0), (0, 0, 0))
        centre = np.array(mask.shape) // 2
        mask = mask.copy()
        mask[:, centre[1] - 2:centre[1] + 3, centre[2] - 2:centre[2] + 3] = False
        m = measure_morphology(mask, VOXEL)
        self.assertAlmostEqual(m.length_smoothed_nm / true, 1.0, delta=0.16)
        self.assertIsNotNone(m.end_to_end_nm)


class WavefrontTests(SimpleTestCase):
    def test_position_grows_from_end_to_end(self):
        mask, true = case("capsule", "turned 1")
        between = span(mask, VOXEL)
        position = between.position
        self.assertEqual(position[mask].min(), 0.0)
        self.assertTrue(np.isinf(position[~mask]).all())
        at_ends = sorted(float(position[end]) for end in between.ends)
        self.assertAlmostEqual(at_ends[1] - at_ends[0], between.distance_nm, delta=1.0)
        self.assertGreater(between.distance_nm, 0.95 * true)       # longer than the axis: it steps between voxels
        self.assertEqual(float(distance_inside(mask, VOXEL, between.ends[0])[between.ends[0]]), 0.0)


def with_fragments(share):
    """``(mask, body)``: a flat body and thin loose slivers beside it that hold ``share`` of the voxels."""
    body = np.pad(case("wide flat disc", "turned 1")[0], ((0, 0), (0, 0), (0, 80)))
    mask = body.copy()
    wanted = round(share / (1 - share) * np.count_nonzero(body))
    free = np.zeros(body.shape, bool)
    free[:, ::3, -70:-4] = True          # one-voxel rows, two apart: they do not touch each other or the body
    free[1::2] = False
    chosen = np.flatnonzero(free)[:wanted]
    mask.flat[chosen] = True
    return mask, body


class LargestPieceTests(SimpleTestCase):
    def test_scraps_change_no_measured_value(self):
        mask, body = with_fragments(0.02)
        whole, alone = (measure_morphology(m, VOXEL).row() for m in (mask, body))
        self.assertGreater(int(whole["n_pieces"]), 3)
        self.assertAlmostEqual(float(whole["outside_largest_frac"]), 0.02, delta=0.001)
        self.assertEqual((whole["fragmented"], alone["fragmented"]), ("false", "false"))
        self.assertEqual((alone["n_pieces"], alone["outside_largest_frac"]), ("1", "0.0"))
        own = ("n_pieces", "outside_largest_frac", "fragmented")
        self.assertEqual({k: v for k, v in whole.items() if k not in own},
                         {k: v for k, v in alone.items() if k not in own})

    def test_two_separate_objects_under_one_id_are_flagged(self):
        one = case("capsule", "on the grid")[0]
        small = ellipsoid((200.0, 200.0, 400.0), (0, 0, 0))[0]
        both = np.zeros((max(one.shape[0], small.shape[0]), max(one.shape[1], small.shape[1]),
                         one.shape[2] + small.shape[2]), bool)
        both[:one.shape[0], :one.shape[1], :one.shape[2]] = one
        both[:small.shape[0], :small.shape[1], one.shape[2]:] = small
        m, alone = measure_morphology(both, VOXEL), measure_morphology(one, VOXEL)
        self.assertEqual((m.pieces, m.fragmented), (2, True))
        self.assertAlmostEqual(m.outside_largest_frac, small.sum() / both.sum())
        self.assertEqual((m.length_nm, m.length_smoothed_nm, m.width_mean_nm, m.surface_area_nm2),
                         (alone.length_nm, alone.length_smoothed_nm, alone.width_mean_nm, alone.surface_area_nm2))

    def test_flag_starts_at_five_percent(self):
        self.assertFalse(measure_morphology(with_fragments(0.045)[0], VOXEL).fragmented)
        self.assertTrue(measure_morphology(with_fragments(0.055)[0], VOXEL).fragmented)

    def test_pieces_that_share_a_corner_are_one(self):
        mask = np.zeros((6, 6, 6), bool)
        mask[1:3, 1:3, 1:3] = mask[3:5, 3:5, 3:5] = True
        kept, pieces, outside = largest_piece(mask)
        self.assertEqual((int(kept.sum()), pieces, outside), (16, 1, 0))
        self.assertEqual(CONNECTED.sum(), 27)

    def test_website_rows_keep_the_volume_of_all_pieces(self):
        mask, body = with_fragments(0.06)
        labels = np.pad(mask, 1).astype(np.uint16)
        with tempfile.TemporaryDirectory(prefix="mito-measure-") as root:
            path = Path(root) / "labels.tif"
            tifffile.imwrite(path, labels)
            row = measure_label_volume(path, tuple(VOXEL))[0]
            slice_io.clear_caches()
        m = measure_morphology(body, VOXEL)
        self.assertEqual(row.voxel_count, int(mask.sum()))
        self.assertAlmostEqual(row.volume_um3, mask.sum() * VOXEL.prod() / 1e9)
        self.assertAlmostEqual(row.length_um, m.length_smoothed_nm / 1000.0)
        self.assertAlmostEqual(row.skeleton_length_um, m.length_nm / 1000.0)
        self.assertIs(row.fragmented, True)
        self.assertGreater(row.n_pieces, 1)
        self.assertAlmostEqual(row.outside_largest_frac, 1 - body.sum() / mask.sum())


class ReviewPageTests(SimpleTestCase):
    def test_a_line_that_replaced_the_skeleton_is_drawn_whole(self):
        for name, turn in (("wide flat disc", "turned 3"), ("closed ring", "turned 1"), ("ring with a tail", "turned 2")):
            with self.subTest(name):
                trace = trace_of(name, turn)
                self.assertEqual(trace.method, METHOD_WAVEFRONT)
                drawn = review.drawn_line(trace)
                self.assertAlmostEqual(drawn.length_nm, length_of(trace), places=6)
                self.assertTrue(drawn.placed.all())
                self.assertEqual(len(drawn.raw), len(np.unique(np.sort(trace.edges, axis=1), axis=0)))
