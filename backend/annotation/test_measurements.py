import io
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import tifffile
from django.core.management import call_command
from django.test import SimpleTestCase

from annotation.measurements import (
    CSV_FIELDS,
    SKIPPED_CROP_LIMIT,
    MeasurementError,
    MitoMeasurement,
    measure_label_volume,
    skeleton_length_nm,
    validate_voxel_size,
)
from annotation.morphology import METHOD_CENTRE_CURVE, METHOD_SKELETON, SHORT_OBJECT_ASPECT, measure_morphology
from annotation.stitching_deliver import MITO_FIELDS
from annotation.visualization import slice_io

VOXEL_ZYX = (30, 16, 16)
COMMAND = "annotation.management.commands.measure_mito"


def tube_along_x(length_voxels=100):
    mask = np.zeros((20, 20, length_voxels + 20), dtype=bool)
    mask[7:13, 7:13, 10 : 10 + length_voxels] = True
    return mask


class SkeletonLengthTests(SimpleTestCase):
    def test_tube_length_matches_physical_extent(self):
        length = skeleton_length_nm(tube_along_x(), VOXEL_ZYX)
        self.assertGreater(length, 1500)
        self.assertLess(length, 1800)

    def test_voxel_size_is_applied_once(self):
        length = skeleton_length_nm(tube_along_x(), VOXEL_ZYX)
        physical_extent = 100 * VOXEL_ZYX[2]
        self.assertLess(length, 2 * physical_extent)

    def test_axis_order_is_zyx(self):
        mask = np.zeros((70, 20, 20), dtype=bool)
        mask[10:60, 7:13, 7:13] = True
        length = skeleton_length_nm(mask, VOXEL_ZYX)
        self.assertGreater(length, 1300)
        self.assertLess(length, 1800)

    def test_empty_and_dust_masks_have_zero_length(self):
        empty = np.zeros((10, 10, 10), dtype=bool)
        self.assertEqual(skeleton_length_nm(empty, VOXEL_ZYX), 0.0)
        dust = np.zeros((10, 10, 10), dtype=bool)
        dust[1:3, 1:3, 1:3] = True
        self.assertEqual(skeleton_length_nm(dust, VOXEL_ZYX), 0.0)

    def test_invalid_voxel_size_is_rejected(self):
        for bad in (None, (30, None, 16), (0, 16, 16), (30, -16, 16), (30, 16)):
            with self.subTest(voxel_size=bad):
                with self.assertRaises(MeasurementError):
                    validate_voxel_size(bad)


class MeasureLabelVolumeTests(SimpleTestCase):
    def tearDown(self):
        slice_io.clear_caches()

    def _measure(self, labels, **kwargs):
        with tempfile.TemporaryDirectory(prefix="mito-measure-") as root:
            path = Path(root) / "labels.tif"
            tifffile.imwrite(path, labels)
            return measure_label_volume(path, VOXEL_ZYX, **kwargs)

    def test_measure_label_volume_from_tiff(self):
        with tempfile.TemporaryDirectory(prefix="mito-measure-") as root:
            path = Path(root) / "labels.tif"
            labels = np.zeros((20, 20, 120), dtype=np.uint16)
            labels[7:13, 7:13, 10:110] = 5
            labels[1:3, 1:3, 1:3] = 9
            tifffile.imwrite(path, labels)

            results = measure_label_volume(path, VOXEL_ZYX)

        self.assertEqual([r.label_id for r in results], [5, 9])
        tube, dust = results
        self.assertEqual(tube.voxel_count, 3600)
        self.assertAlmostEqual(tube.volume_um3, 3600 * 30 * 16 * 16 / 1e9)
        self.assertGreater(tube.skeleton_length_um, 1.5)
        self.assertLess(tube.skeleton_length_um, 1.8)
        self.assertEqual(dust.voxel_count, 8)
        self.assertEqual(dust.skeleton_length_um, 0.0)

    def test_missing_label_file_raises(self):
        with self.assertRaises(MeasurementError):
            measure_label_volume(Path("/nonexistent/labels.tif"), VOXEL_ZYX)

    def test_label_over_crop_limit_is_skipped_and_others_still_measured(self):
        labels = np.zeros((20, 20, 120), dtype=np.uint16)
        labels[7:13, 7:13, 10:110] = 5    # padded crop 10 x 10 x 104 = 10,400
        labels[14:18, 14:18, 40:60] = 7   # padded crop 8 x 8 x 24 = 1,536

        tube, blob = self._measure(labels, max_crop_voxels=5000)

        self.assertEqual(tube.label_id, 5)
        self.assertEqual(tube.skipped_reason, SKIPPED_CROP_LIMIT)
        self.assertIsNone(tube.skeleton_length_um)
        self.assertEqual(tube.voxel_count, 3600)
        self.assertAlmostEqual(tube.volume_um3, 3600 * 30 * 16 * 16 / 1e9)
        self.assertFalse(tube.touches_edge)
        self.assertEqual(blob.label_id, 7)
        self.assertIsNone(blob.skipped_reason)
        self.assertIsNotNone(blob.skeleton_length_um)
        self.assertEqual(blob.voxel_count, 320)

    def test_crop_limit_allows_a_crop_exactly_at_the_limit(self):
        labels = np.zeros((20, 20, 120), dtype=np.uint16)
        labels[7:13, 7:13, 10:110] = 5
        with self.subTest(max_crop_voxels=10399):
            (tube,) = self._measure(labels, max_crop_voxels=10399)
            self.assertEqual(tube.skipped_reason, SKIPPED_CROP_LIMIT)
        with self.subTest(max_crop_voxels=10400):
            (tube,) = self._measure(labels, max_crop_voxels=10400)
            self.assertIsNone(tube.skipped_reason)
            self.assertGreater(tube.skeleton_length_um, 1.5)
            self.assertLess(tube.skeleton_length_um, 1.8)

    def test_touches_edge_flags_each_face_and_not_near_misses(self):
        labels = np.zeros((20, 20, 40), dtype=np.uint16)
        labels[0:2, 8:10, 8:10] = 1      # low z face
        labels[18:20, 8:10, 8:10] = 2    # high z face
        labels[8:10, 0:2, 20:22] = 3     # low y face
        labels[8:10, 18:20, 20:22] = 4   # high y face
        labels[4:6, 4:6, 0:2] = 5        # low x face
        labels[14:16, 14:16, 38:40] = 6  # high x face
        labels[8:10, 8:10, 28:30] = 7    # interior
        labels[8:10, 8:10, 37:39] = 8    # one voxel short of high x face
        labels[8:10, 8:10, 1:3] = 9      # one voxel in from low x face

        results = self._measure(labels)

        self.assertEqual(
            {r.label_id: r.touches_edge for r in results},
            {1: True, 2: True, 3: True, 4: True, 5: True, 6: True, 7: False, 8: False, 9: False},
        )
        self.assertTrue(all(r.skipped_reason is None for r in results))
        self.assertTrue(all(r.skeleton_length_um is not None for r in results))


# Every field measure_morphology fills; None where a value is not available.
MORPHOLOGY_ROW_FIELDS = ("length_um", "length_raw_um", "length_method", "short_object", "width_mean_nm",
                         "width_median_nm", "width_min_nm", "width_max_nm", "branch_points", "endpoints",
                         "longest_path_um", "longest_path_raw_um", "end_to_end_um", "tortuosity",
                         "surface_area_um2", "sphericity", "n_pieces", "outside_largest_frac", "fragmented")
MASK_FIELDS = ("surface_area_um2", "sphericity", "n_pieces", "outside_largest_frac", "fragmented")
SKELETON_FIELDS = tuple(f for f in MORPHOLOGY_ROW_FIELDS if f not in MASK_FIELDS)


def near_sphere(labels, lid, corner):
    """An ellipsoid of semi-axes (4, 8, 8) voxels, 240 x 256 x 256 nm at VOXEL_ZYX: about as
    wide as long, so morphology measures it along its centre curve and flags it short."""
    z0, y0, x0 = corner
    zz, yy, xx = np.mgrid[0:14, 0:22, 0:22]
    inside = ((zz - 7) / 4) ** 2 + ((yy - 11) / 8) ** 2 + ((xx - 11) / 8) ** 2 <= 1
    labels[z0:z0 + 14, y0:y0 + 22, x0:x0 + 22][inside] = lid


class CorrectedLengthTests(SimpleTestCase):
    """measure_label_volume reports measure_morphology's corrected length and morphology."""

    def tearDown(self):
        slice_io.clear_caches()

    def _measure(self, labels, **kwargs):
        with tempfile.TemporaryDirectory(prefix="mito-measure-") as root:
            path = Path(root) / "labels.tif"
            tifffile.imwrite(path, labels)
            return {r.label_id: r for r in measure_label_volume(path, VOXEL_ZYX, **kwargs)}

    def test_straight_tube_corrected_is_nearer_the_true_length_than_raw(self):
        # A 6 x 6 voxel tube 100 voxels along X: 100 x 16 nm = 1.600 um long, end face to end
        # face. The tube is an even number of voxels across, so its axis lies between voxel
        # rows and the raw skeleton zigzags between them: it reads long. Smoothing removes
        # the zigzag and the end caps reach the flat ends.
        labels = np.zeros((20, 20, 120), dtype=np.uint16)
        labels[7:13, 7:13, 10:110] = 5
        tube = self._measure(labels)[5]
        true_um = 100 * VOXEL_ZYX[2] / 1000.0
        self.assertEqual(tube.length_method, METHOD_SKELETON)
        self.assertGreater(tube.length_raw_um, tube.length_um)
        self.assertGreater(tube.length_raw_um, true_um * 1.04)           # measured: +5.9 %
        self.assertLess(abs(tube.length_um - true_um), 0.025 * true_um)  # measured: +1.5 %
        self.assertEqual(tube.skeleton_length_um, tube.length_raw_um)
        # Straight: one path, two ends, tortuosity near 1, about 6 voxels (96 nm) wide.
        self.assertEqual((tube.branch_points, tube.endpoints), (0, 2))
        self.assertAlmostEqual(tube.longest_path_um, tube.length_um)
        self.assertAlmostEqual(tube.longest_path_raw_um, tube.length_raw_um)
        self.assertLess(tube.tortuosity, 1.03)
        self.assertGreater(tube.width_median_nm, 90)
        self.assertLess(tube.width_median_nm, 130)
        self.assertFalse(tube.short_object)

    def test_corrected_length_equals_measure_morphology_on_the_same_crop(self):
        # Label 5 is interior; label 3 lies on the z = 0 face, so its end there is cut off and
        # must be passed to measure_morphology as a cut box (the layer z = 0 of its crop).
        labels = np.zeros((20, 20, 120), dtype=np.uint16)
        labels[7:13, 7:13, 10:110] = 5
        labels[0:4, 14:18, 30:80] = 3
        rows = self._measure(labels)
        # Crops padded by CROP_PAD = 2 and clipped to the array, as measure_label_volume does.
        cases = {
            5: (labels[5:15, 5:15, 8:112] == 5, ()),
            3: (labels[0:6, 12:20, 28:82] == 3, [(0, 1, 0, 8, 0, 54)]),
        }
        for lid, (crop, cut_boxes) in cases.items():
            with self.subTest(label=lid):
                expected = measure_morphology(crop, VOXEL_ZYX, cut_boxes=cut_boxes)
                row = rows[lid]
                self.assertEqual(row.length_um, expected.length_smoothed_nm / 1000.0)
                self.assertEqual(row.length_raw_um, expected.length_nm / 1000.0)
                self.assertEqual(row.skeleton_length_um, expected.length_nm / 1000.0)
                self.assertEqual(row.length_method, expected.length_method)
                self.assertEqual(row.short_object, expected.short_object)
                self.assertEqual(row.longest_path_um, expected.longest_path_smoothed_nm / 1000.0)
                self.assertEqual(row.longest_path_raw_um, expected.longest_path_nm / 1000.0)
                self.assertEqual(row.end_to_end_um, expected.end_to_end_nm / 1000.0)
                self.assertEqual(row.surface_area_um2, expected.surface_area_nm2 / 1e6)
                for field in ("width_mean_nm", "width_median_nm", "width_min_nm", "width_max_nm",
                              "branch_points", "endpoints", "tortuosity", "sphericity"):
                    self.assertEqual(getattr(row, field), getattr(expected, field), field)

    def test_length_method_and_short_object_follow_morphology(self):
        labels = np.zeros((30, 30, 150), dtype=np.uint16)
        labels[7:13, 7:13, 10:110] = 5
        near_sphere(labels, 6, (4, 4, 120))
        rows = self._measure(labels)
        tube, blob = rows[5], rows[6]
        self.assertEqual((tube.length_method, tube.short_object), (METHOD_SKELETON, False))
        self.assertEqual((blob.length_method, blob.short_object), (METHOD_CENTRE_CURVE, True))
        # short_object is morphology's rule: corrected length < SHORT_OBJECT_ASPECT x widest.
        for row in (tube, blob):
            self.assertEqual(row.short_object, row.length_um * 1000 < SHORT_OBJECT_ASPECT * row.width_max_nm)
        # The blob is 256 nm across in X and Y; its corrected length is that diameter within
        # 3 % (measured: -2 %), while the raw skeleton reads long (measured: +15 %).
        self.assertLess(abs(blob.length_um - 0.256), 0.03 * 0.256)
        self.assertGreater(blob.length_raw_um, blob.length_um)

    def test_dust_has_no_length_or_skeleton_values_not_zeros(self):
        labels = np.zeros((20, 20, 40), dtype=np.uint16)
        labels[7:13, 7:13, 10:30] = 5
        labels[1:3, 1:3, 1:3] = 9    # 8 voxels, under the 100-voxel dust size
        dust = self._measure(labels)[9]
        for field in SKELETON_FIELDS:
            self.assertIsNone(getattr(dust, field), field)
        # The mask is still there, so its surface is measured; only skeleton values are missing.
        self.assertGreater(dust.surface_area_um2, 0)
        self.assertIsNotNone(dust.sphericity)
        # The old field keeps its old value so existing readers do not change.
        self.assertEqual(dust.skeleton_length_um, 0.0)

    def test_crop_limit_skip_has_no_morphology(self):
        labels = np.zeros((20, 20, 120), dtype=np.uint16)
        labels[7:13, 7:13, 10:110] = 5    # padded crop 10,400 voxels
        tube = self._measure(labels, max_crop_voxels=5000)[5]
        self.assertEqual(tube.skipped_reason, SKIPPED_CROP_LIMIT)
        self.assertIsNone(tube.skeleton_length_um)
        for field in MORPHOLOGY_ROW_FIELDS:
            self.assertIsNone(getattr(tube, field), field)

    def test_csv_fields_follow_the_delivery_order(self):
        # The delivery's columns that a per-volume row has, in the delivery's order, under the
        # delivery's names (length_um corrected, raw lengths last).
        delivered = [MITO_FIELDS.index(f) for f in CSV_FIELDS if f in MITO_FIELDS]
        self.assertEqual(delivered, sorted(delivered))
        self.assertEqual(CSV_FIELDS[-2:], ("length_raw_um", "longest_path_raw_um"))
        self.assertLess(CSV_FIELDS.index("length_um"), CSV_FIELDS.index("length_raw_um"))
        self.assertNotIn("skeleton_length_um", CSV_FIELDS)
        self.assertTrue(set(CSV_FIELDS) <= {f.name for f in MitoMeasurement.__dataclass_fields__.values()})


class MeasureMitoCommandTests(SimpleTestCase):
    ROWS = [
        MitoMeasurement(5, 3600, 0.027648, 1.6, touches_edge=False, length_um=1.5, length_raw_um=1.6,
                        length_method="skeleton", short_object=False, width_mean_nm=110.5, width_median_nm=111.0,
                        width_min_nm=96.0, width_max_nm=130.0, branch_points=0, endpoints=2, longest_path_um=1.5,
                        longest_path_raw_um=1.6, end_to_end_um=1.45, tortuosity=1.0344827586,
                        surface_area_um2=0.78, sphericity=0.56, n_pieces=2, outside_largest_frac=0.01,
                        fragmented=False),
        MitoMeasurement(6, 40000000, 307.2, None, touches_edge=True, skipped_reason=SKIPPED_CROP_LIMIT),
        # Below the dust size: no skeleton, so only the mask-derived values.
        MitoMeasurement(7, 8, 6.144e-05, 0.0, touches_edge=True, surface_area_um2=0.0067, sphericity=1.13),
    ]

    def test_csv_has_skip_and_edge_columns_and_spacing_is_converted_once(self):
        volume = SimpleNamespace(pk=38, has_label=True, label_location="labels.tif")
        label_path = Path("/data/labels.tif")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch(f"{COMMAND}.Volume") as volume_model, \
                mock.patch(f"{COMMAND}.measurement_spacing", return_value={"voxel_size_um_zyx": (0.03, 0.008, 0.008)}), \
                mock.patch(f"{COMMAND}.resolve_path", return_value=label_path), \
                mock.patch(f"{COMMAND}.measure_label_volume", return_value=self.ROWS) as measure:
            volume_model.objects.get.return_value = volume
            call_command("measure_mito", "--volume", "38", stdout=out, stderr=err)

        path_arg, voxel_arg = measure.call_args.args
        self.assertEqual(path_arg, label_path)
        self.assertEqual([round(v, 6) for v in voxel_arg], [30, 8, 8])
        self.assertEqual(out.getvalue().splitlines(), [
            "label_id,voxel_count,volume_um3,length_um,touches_edge,skipped_reason,width_mean_nm,width_median_nm,"
            "width_min_nm,width_max_nm,branch_points,endpoints,longest_path_um,end_to_end_um,tortuosity,"
            "surface_area_um2,sphericity,short_object,length_method,n_pieces,outside_largest_frac,fragmented,"
            "length_raw_um,longest_path_raw_um",
            "5,3600,0.027648,1.5,false,,110.5,111,96,130,0,2,1.5,1.45,1.03448,0.78,0.56,false,skeleton,2,0.01,false,1.6,1.6",
            "6,40000000,307.2,,true,crop_limit,,,,,,,,,,,,,,,,,,",
            "7,8,6.144e-05,,true,,,,,,,,,,,0.0067,1.13,,,,,,,",
        ])
        self.assertIn("measured 3 label(s) in volume 38", err.getvalue())
