"""A hard case remembers what its object looked like when it was raised.

``HardCase`` stores a label id and a camera, so after a merge, split,
renumbering or delete the id can point at a different object or at nothing.
Recording the label's voxel count and bounding box at creation lets the case
page say so instead of silently soloing the wrong thing.
"""

import os
import tempfile

import numpy as np
import tifffile
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import AnnotatorProfile, UserProfile
from annotation.cellable_port import labels_3d
from annotation.label_paths import working_label_rel_path
from annotation.models import AnnotationTask, HardCase
from annotation.visualization import slice_io
from core.choices import LabelType, TaskStatus, TaskType, UserRole
from projects.services import create_project
from volumes.models import Volume

User = get_user_model()
_TMP = tempfile.mkdtemp(prefix="mito-hard-case-check-")
SHAPE = (4, 8, 8)


@override_settings(MITO_DATA_ROOT=_TMP, MEDIA_ROOT=_TMP)
class HardCaseObjectCheckTests(TestCase):
    def setUp(self):
        slice_io.clear_caches()
        self.manager = self._user("hc_mgr", UserRole.MANAGER)
        self.annotator = self._user("hc_ann", UserRole.ANNOTATOR, annotator=True)
        self.project = create_project(title="HC", created_by=self.manager, reviewed=True)
        rel = "images/hc.tif"
        os.makedirs(os.path.join(_TMP, "images"), exist_ok=True)
        tifffile.imwrite(os.path.join(_TMP, rel), np.full(SHAPE, 100, dtype=np.uint8))
        self.volume = Volume.objects.create(
            project=self.project, name="hc", image_path=rel,
            label_type=LabelType.NONE, shape_z=4, shape_y=8, shape_x=8,
        )
        self.task = AnnotationTask.objects.create(
            project=self.project, volume=self.volume, assigned_to=self.annotator,
            z_start=0, z_end=4, y_end=8, x_end=8,
            task_type=TaskType.MANUAL_ANNOTATION, status=TaskStatus.ASSIGNED,
        )
        mask = np.zeros(SHAPE, dtype=np.uint16)
        mask[0:2, 0:4, 0:5] = 5  # 40 voxels, bbox z0-2 y0-4 x0-5
        self._write(mask)

    def _user(self, name, role, annotator=False):
        user = User.objects.create_user(name, password="x")
        UserProfile.objects.filter(user=user).update(role=role)
        if annotator:
            AnnotatorProfile.objects.create(user=user, is_active_annotator=True)
        return User.objects.get(pk=user.pk)

    def _write(self, mask):
        path = os.path.join(_TMP, working_label_rel_path(self.volume))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tifffile.imwrite(path, mask)
        slice_io.clear_caches()
        labels_3d.forget_summary(path)

    def _client(self):
        client = APIClient()
        client.force_authenticate(user=self.annotator)
        return client

    def _raise_case(self):
        response = self._client().post(
            f"/api/tasks/{self.task.id}/hard-cases/", {"label_id": 5}, format="json"
        )
        self.assertEqual(response.status_code, 201, response.content)
        return HardCase.objects.get(pk=response.json()["id"])

    def _open(self, case):
        response = self._client().get(f"/api/hard-cases/{case.id}/")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["object_check"]

    def test_creation_records_voxel_count_and_bounding_box(self):
        case = self._raise_case()
        self.assertEqual(case.label_voxel_count, 40)
        self.assertEqual(case.label_bbox, [0, 2, 0, 4, 0, 5])

    def test_unchanged_object_raises_no_warning(self):
        case = self._raise_case()
        check = self._open(case)
        self.assertEqual(check["status"], "unchanged")
        self.assertEqual(check["message"], "")

    def test_deleted_label_is_reported_missing(self):
        case = self._raise_case()
        self._write(np.zeros(SHAPE, dtype=np.uint16))
        check = self._open(case)
        self.assertEqual(check["status"], "missing")
        self.assertEqual(
            check["message"], "This object no longer exists in the working version."
        )

    def test_large_voxel_change_is_reported_changed(self):
        case = self._raise_case()
        mask = np.zeros(SHAPE, dtype=np.uint16)
        mask[0:1, 0:4, 0:5] = 5  # 20 voxels: -50 %
        self._write(mask)
        check = self._open(case)
        self.assertEqual(check["status"], "changed")
        self.assertEqual(check["message"], "This object has changed since the case was raised.")

    def test_same_size_elsewhere_is_reported_changed(self):
        case = self._raise_case()
        mask = np.zeros(SHAPE, dtype=np.uint16)
        mask[2:4, 4:8, 3:8] = 5  # same 40 voxels, bbox no longer overlaps
        self._write(mask)
        self.assertEqual(self._open(case)["status"], "changed")

    def test_small_edit_is_not_a_change(self):
        case = self._raise_case()
        mask = np.zeros(SHAPE, dtype=np.uint16)
        mask[0:2, 0:4, 0:5] = 5
        mask[0, 0, 0] = 0  # 39 voxels: -2.5 %
        self._write(mask)
        self.assertEqual(self._open(case)["status"], "unchanged")

    def test_case_recorded_before_the_fields_existed_is_not_checked(self):
        case = self._raise_case()
        HardCase.objects.filter(pk=case.pk).update(label_voxel_count=None, label_bbox=None)
        self._write(np.zeros(SHAPE, dtype=np.uint16))
        check = self._open(case)
        self.assertEqual(check["status"], "unknown")
        self.assertEqual(check["message"], "")

    def test_list_does_not_run_the_check(self):
        self._raise_case()
        response = self._client().get("/api/hard-cases/")
        self.assertEqual(response.status_code, 200)
        rows = response.json()
        rows = rows["results"] if isinstance(rows, dict) else rows
        self.assertNotIn("object_check", rows[0])
