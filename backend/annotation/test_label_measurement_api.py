"""GET /api/tasks/<id>/labels/<label_id>/measurements/ (the viewer's Details panel)."""
import os
import tempfile
import threading
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

import numpy as np
import tifffile
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from annotation import label_measurement
from annotation.cellable_port.label_state import LabelMetadataStore
from annotation.label_paths import working_label_metadata_rel_path, working_label_rel_path
from annotation.measurement_jobs import MAX_CROP_VOXELS
from annotation.measurements import MitoMeasurement, measure_label_volume
from annotation.models import AnnotationTask
from annotation.morphology import METHOD_VERSION
from annotation.services import get_label_slice_ids, get_labels_summary, set_label_slice_ids
from annotation.visualization import slice_io
from annotation.visualization.slice_io import encode_label_rle
from core.choices import LabelType, TaskStatus
from projects.models import Project
from volumes.models import Volume

VOXEL_NM = (30.0, 16.0, 16.0)
MODULE = "annotation.label_measurement"


def example_labels():
    labels = np.zeros((20, 40, 120), dtype=np.int32)
    labels[7:13, 7:13, 10:110] = 5      # a tube clear of every face
    labels[7:13, 25:31, 0:60] = 6       # reaches the x = 0 face
    labels[1:3, 1:3, 1:3] = 9           # 8 voxels: below the dust size
    labels[14:18, 33:38, 20:50] = 11    # two pieces under one ID
    labels[14:18, 33:38, 70:100] = 11
    return labels


class LabelMeasurementAPITests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="mito-label-measure-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        override = override_settings(MITO_DATA_ROOT=str(self.root))
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(slice_io.clear_caches)
        self.addCleanup(label_measurement.clear_cache)
        label_measurement.clear_cache()
        users = get_user_model()
        self.owner = users.objects.create_user("owner")
        self.annotator = users.objects.create_user("annotator")
        self.outsider = users.objects.create_user("outsider")
        self.manager = users.objects.create_superuser("manager", password="test")
        self.project = Project.objects.create(title="Measure", created_by=self.owner)
        self.volume = Volume.objects.create(
            project=self.project, name="=Tube 1", image_path="image.tif", label_path="labels.tif",
            label_type=LabelType.PARTIAL, shape_z=20, shape_y=40, shape_x=120,
            voxel_size_z=0.030, voxel_size_y=0.016, voxel_size_x=0.016,
        )
        self.task = AnnotationTask.objects.create(
            volume=self.volume, project=self.project, assigned_to=self.annotator,
            status=TaskStatus.IN_PROGRESS, z_start=0, z_end=20, y_start=0, y_end=40, x_start=0, x_end=120,
        )
        tifffile.imwrite(self.root / "image.tif", np.zeros((20, 40, 120), dtype=np.uint8))
        self.working = self.root / working_label_rel_path(self.volume)
        self.working.parent.mkdir(parents=True, exist_ok=True)
        tifffile.imwrite(self.working, example_labels())
        self.client = APIClient()
        self.client.force_authenticate(self.annotator)

    def get(self, label_id=5, query="", task=None):
        return self.client.get(f"/api/tasks/{(task or self.task).pk}/labels/{label_id}/measurements/{query}")

    def files(self):
        return {str(p.relative_to(self.root)): (p.stat().st_mtime_ns, p.read_bytes())
                for p in self.root.rglob("*") if p.is_file()}

    def test_values_equal_the_full_run_for_every_label(self):
        full = {m.label_id: asdict(m) for m in
                measure_label_volume(self.working, VOXEL_NM, max_crop_voxels=MAX_CROP_VOXELS)}
        self.assertEqual(set(full), {5, 6, 9, 11})
        for label_id, expected in full.items():
            response = self.get(label_id)
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(response.data["row"], expected)
        self.assertFalse(full[5]["touches_edge"])
        self.assertTrue(full[6]["touches_edge"])
        self.assertTrue(full[11]["fragmented"])
        self.assertGreater(full[5]["length_um"], 1)

    def test_payload_names_the_volume_voxel_size_and_method(self):
        data = self.get().data
        self.assertEqual(data["voxel_size_nm_zyx"], list(VOXEL_NM))
        self.assertEqual(data["method"], METHOD_VERSION)
        self.assertEqual((data["volume_id"], data["volume_name"]), (self.volume.pk, "=Tube 1"))
        self.assertEqual(data["reason"], "")
        # The token the editor already compares its planes and saves with.
        self.assertEqual(data["revision"], get_label_slice_ids(self.volume, "z", 0)["revision"])

    def test_access_is_the_labels_summary_access(self):
        summary = f"/api/tasks/{self.task.pk}/labels-summary/"
        for user, status in ((None, 401), (self.outsider, 403), (self.owner, 200),
                             (self.annotator, 200), (self.manager, 200)):
            self.client.force_authenticate(user)
            self.assertEqual(self.client.get(summary).status_code, status)
            self.assertEqual(self.get().status_code, status)
        self.client.force_authenticate(self.annotator)
        self.assertEqual(self.client.post(f"/api/tasks/{self.task.pk}/labels/5/measurements/").status_code, 405)

    def test_reading_writes_nothing(self):
        before = self.files()
        volume_before = Volume.objects.filter(pk=self.volume.pk).values().get()
        for label_id in (5, 9, 404):
            self.get(label_id)
        self.assertEqual(self.files(), before)
        self.assertEqual(Volume.objects.filter(pk=self.volume.pk).values().get(), volume_before)

    def test_without_a_working_copy_it_measures_what_the_summary_lists_and_seeds_nothing(self):
        self.working.unlink()
        labels = example_labels()
        labels[labels == 5] = 77
        tifffile.imwrite(self.root / "labels.tif", labels)
        self.assertIn(77, [row["id"] for row in get_labels_summary(self.volume)["labels"]])
        before = self.files()
        self.assertEqual(self.get(77).data["row"]["voxel_count"], 3600)
        self.assertEqual(self.get(5).status_code, 404)
        self.assertEqual(self.files(), before)
        self.assertFalse(self.working.exists())

    def test_no_saved_labels_at_all(self):
        self.working.unlink()
        response = self.get()
        self.assertEqual(response.status_code, 404)
        self.assertIn("no saved labels", response.data["detail"])

    def test_missing_voxel_size_gives_the_count_and_no_physical_value(self):
        Volume.objects.filter(pk=self.volume.pk).update(voxel_size_y=None)
        response = self.get(6)
        self.assertEqual(response.status_code, 200, response.data)
        row = response.data["row"]
        self.assertEqual((row["voxel_count"], row["touches_edge"], row["skipped_reason"]), (2160, True, "no_voxel_size"))
        for field in MitoMeasurement.__dataclass_fields__:
            if field not in ("label_id", "voxel_count", "touches_edge", "skipped_reason"):
                self.assertIsNone(row[field], field)
        self.assertIsNone(response.data["voxel_size_nm_zyx"])
        self.assertIn("voxel size", response.data["reason"])

    def test_voxel_size_from_the_image_header_is_used(self):
        Volume.objects.filter(pk=self.volume.pk).update(voxel_size_z=None, voxel_size_y=None, voxel_size_x=None)
        tifffile.imwrite(self.root / "image.tif", np.zeros((20, 40, 120), dtype=np.uint8), imagej=True,
                         resolution=(1 / 16, 1 / 16), metadata={"axes": "ZYX", "unit": "nm", "spacing": 30})
        self.assertEqual(self.get().data["voxel_size_nm_zyx"], [30, 16, 16])

    def test_too_large_keeps_volume_and_count(self):
        with patch("annotation.measurement_jobs.MAX_CROP_VOXELS", 5000):
            response = self.get()
        self.assertEqual(response.status_code, 200, response.data)
        row = response.data["row"]
        self.assertEqual((row["voxel_count"], row["skipped_reason"]), (3600, "crop_limit"))
        self.assertAlmostEqual(row["volume_um3"], 3600 * 0.030 * 0.016 * 0.016)
        self.assertIsNone(row["length_um"])
        self.assertIsNone(row["surface_area_um2"])
        self.assertIn("too large", response.data["reason"])

    def test_too_small_for_a_length_is_null_not_zero(self):
        row = self.get(9).data["row"]
        self.assertEqual(row["voxel_count"], 8)
        self.assertGreater(row["volume_um3"], 0)
        self.assertIsNone(row["skipped_reason"])
        for field in ("length_um", "width_mean_nm", "width_max_nm", "tortuosity", "branch_points"):
            self.assertIsNone(row[field], field)

    def test_unknown_label_and_background_are_404(self):
        for label_id in (0, 404):
            response = self.get(label_id)
            self.assertEqual(response.status_code, 404)
            self.assertIn(f"Label {label_id} ", response.data["detail"])

    def test_tracked_label_without_voxels_says_so(self):
        path = self.root / working_label_metadata_rel_path(self.volume)
        path.parent.mkdir(parents=True, exist_ok=True)
        store = LabelMetadataStore()
        store.mark_edited(42)
        store.save(str(path))
        response = self.get(42)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["row"]["voxel_count"], 0)
        self.assertEqual(response.data["row"]["skipped_reason"], "no_voxels")
        self.assertIsNone(response.data["row"]["volume_um3"])
        self.assertIn("no voxels", response.data["reason"])

    def test_snapshot_request_is_refused_without_working_numbers(self):
        with patch(f"{MODULE}.measure_label_crop") as measure:
            response = self.get(query="?submission=1")
        self.assertEqual(response.status_code, 400)
        self.assertIn("not available for submission snapshots", response.data["detail"])
        self.assertNotIn("row", response.data)
        measure.assert_not_called()
        self.client.force_authenticate(self.outsider)
        self.assertEqual(self.get(query="?submission=1").status_code, 403)

    def _changing(self, change):
        real = label_measurement.measure_label_crop

        def measure(*args, **kwargs):
            row = real(*args, **kwargs)
            change()
            return row
        return patch(f"{MODULE}.measure_label_crop", side_effect=measure)

    def test_file_changed_while_measuring_is_not_returned_or_cached(self):
        def edit():
            stat = self.working.stat()
            os.utime(self.working, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
        with self._changing(edit):
            response = self.get()
        self.assertEqual(response.status_code, 409)
        self.assertIn("changed while", response.data["detail"])
        self.assertNotIn("row", response.data)
        self.assertEqual(len(label_measurement._cache), 0)
        self.assertEqual(self.get().status_code, 200)

    def test_voxel_size_changed_while_measuring_is_not_returned(self):
        with self._changing(lambda: Volume.objects.filter(pk=self.volume.pk).update(voxel_size_x=0.032)):
            self.assertEqual(self.get().status_code, 409)
        self.assertEqual(self.get().data["voxel_size_nm_zyx"], [30, 16, 32])

    def test_crop_that_disagrees_with_the_summary_is_a_mixed_read(self):
        get_labels_summary(self.volume)     # primes the per-file summary
        with patch("annotation.visualization.slice_io.open_label_volume_readonly",
                   return_value=np.zeros((20, 40, 120), dtype=np.int32)):
            self.assertEqual(self.get().status_code, 409)

    def test_cache_serves_repeats_and_refreshes_after_a_saved_edit(self):
        with patch(f"{MODULE}.measure_label_crop", side_effect=label_measurement.measure_label_crop) as measure:
            first = self.get()
            self.assertEqual(self.get().data, first.data)
            self.assertEqual(measure.call_count, 1)

            plane = example_labels()[8]
            plane[7:13, 100:110] = 0
            set_label_slice_ids(self.volume, "z", 8, plane.shape, encode_label_rle(plane))
            after = self.get()
            self.assertEqual(measure.call_count, 2)
        self.assertEqual(after.data["row"]["voxel_count"], 3600 - 60)
        self.assertNotEqual(after.data["revision"], first.data["revision"])

        Volume.objects.filter(pk=self.volume.pk).update(voxel_size_z=0.060)
        self.assertAlmostEqual(self.get().data["row"]["volume_um3"], 2 * after.data["row"]["volume_um3"])

    def test_cache_is_bounded(self):
        with patch(f"{MODULE}.MAX_CACHED_ROWS", 2):
            for label_id in (5, 6, 9):
                self.get(label_id)
            self.assertEqual(len(label_measurement._cache), 2)

    def test_busy_is_a_503_and_a_cached_label_is_still_served(self):
        self.assertEqual(self.get(5).status_code, 200)
        with patch(f"{MODULE}.BUSY_WAIT_SECONDS", 0.01), label_measurement._slot:
            response = self.get(6)
            self.assertEqual(self.get(5).status_code, 200)
        self.assertEqual(response.status_code, 503)
        self.assertIn("Try again", response.data["detail"])
        self.assertEqual(self.get(6).status_code, 200)

    def test_waits_briefly_for_the_running_measurement(self):
        label_measurement._slot.acquire()
        timer = threading.Timer(0.1, label_measurement._slot.release)
        timer.start()
        self.addCleanup(timer.join)
        self.assertEqual(self.get().status_code, 200)

    def test_library_and_temp_folder_failures_are_readable_and_free_the_slot(self):
        for error, text in ((ImportError("No module named 'kimimaro'"), "kimimaro"),
                            (FileNotFoundError("No usable temporary directory"), "temporary folder")):
            with patch(f"{MODULE}.measure_label_crop", side_effect=error), self.assertLogs(MODULE, "ERROR"):
                response = self.get()
            self.assertEqual(response.status_code, 503)
            self.assertIn(text, response.data["detail"])
            self.assertFalse(label_measurement._slot.locked())
        with patch(f"{MODULE}.measure_label_crop", side_effect=RuntimeError("secret path")), \
                self.assertLogs(MODULE, "ERROR"):
            response = self.get()
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("secret", response.data["detail"])
        self.assertEqual(len(label_measurement._cache), 0)
