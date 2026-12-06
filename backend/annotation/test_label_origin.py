"""Tool-created labels are registered as Proposed with their tool's origin.

The editor saves every plane through ``PUT /api/tasks/<id>/label-ids/``. SAM,
Track, Split and seeded watershed results reach that PUT as ordinary pending
planes, so the request has to say which of its brand-new ids a tool made:
``new_label_origins: {id: "ai" | "tracking" | "split" | "watershed"}``.
"""

import os
import tempfile

import numpy as np
import tifffile
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import AnnotatorProfile, UserProfile
from annotation.label_paths import working_label_metadata_rel_path, working_label_rel_path
from annotation.models import AnnotationTask
from annotation.visualization import slice_io
from annotation.visualization.slice_io import decode_label_rle, encode_label_rle
from core.choices import LabelType, TaskType, UserRole
from projects.services import create_project
from volumes.models import Volume

User = get_user_model()
_TMP = tempfile.mkdtemp(prefix="mito-label-origin-")
SHAPE = (6, 32, 32)


@override_settings(MITO_DATA_ROOT=_TMP, MEDIA_ROOT=_TMP)
class LabelOriginTests(TestCase):
    def setUp(self):
        slice_io.clear_caches()
        self.annotator = User.objects.create_user("lo_ann", password="x")
        UserProfile.objects.filter(user=self.annotator).update(role=UserRole.ANNOTATOR)
        AnnotatorProfile.objects.create(user=self.annotator, is_active_annotator=True)
        self.annotator = User.objects.get(pk=self.annotator.pk)
        self.project = create_project(title="LO", created_by=self.annotator, reviewed=True)
        rel = "images/lo.tif"
        os.makedirs(os.path.join(_TMP, "images"), exist_ok=True)
        tifffile.imwrite(os.path.join(_TMP, rel), np.full(SHAPE, 80, dtype=np.uint8))
        self.volume = Volume.objects.create(
            project=self.project, name="lo", image_path=rel, label_type=LabelType.NONE,
            shape_z=SHAPE[0], shape_y=SHAPE[1], shape_x=SHAPE[2],
        )
        for rel_path in (working_label_rel_path(self.volume),
                         working_label_metadata_rel_path(self.volume)):
            for candidate in (os.path.join(_TMP, rel_path), os.path.join(_TMP, rel_path) + ".bak"):
                if os.path.exists(candidate):
                    os.remove(candidate)
        self.task = AnnotationTask.objects.create(
            project=self.project, volume=self.volume, assigned_to=self.annotator,
            z_start=0, z_end=SHAPE[0], y_end=SHAPE[1], x_end=SHAPE[2],
            task_type=TaskType.MANUAL_ANNOTATION,
        )
        self.client_ = APIClient()
        self.client_.force_authenticate(user=self.annotator)

    def _plane(self, z):
        res = self.client_.get(f"/api/tasks/{self.task.id}/label-ids/?axis=z&index={z}")
        self.assertEqual(res.status_code, 200, res.content)
        return decode_label_rle(res.json()["runs"], tuple(res.json()["shape"]))

    def _put(self, z, label_id, *, origins=None, box=(0, 4, 0, 4), expect=200):
        arr = self._plane(z)
        y0, y1, x0, x1 = box
        arr[y0:y1, x0:x1] = label_id
        body = {"axis": "z", "index": z, "shape": list(arr.shape),
                "runs": encode_label_rle(arr), "origin": "manual"}
        if origins is not None:
            body["new_label_origins"] = origins
        res = self.client_.put(f"/api/tasks/{self.task.id}/label-ids/", body, format="json")
        self.assertEqual(res.status_code, expect, res.content)
        return res

    def _row(self, label_id):
        res = self.client_.get(f"/api/tasks/{self.task.id}/labels-summary/")
        return {row["id"]: row for row in res.json()["labels"]}.get(label_id)

    def _state(self, label_id):
        row = self._row(label_id)
        return (row["state"], row["origin"])

    def test_each_tool_origin_registers_a_new_id_as_proposed(self):
        for label_id, origin in ((3, "ai"), (4, "tracking"), (5, "split"), (6, "watershed")):
            self._put(1, label_id, origins={str(label_id): origin},
                      box=(label_id * 4, label_id * 4 + 3, 0, 4))
            self.assertEqual(self._state(label_id), ("proposed", origin))

    def test_ai_origin_keeps_the_single_plane_revert_snapshot(self):
        self._put(2, 7, origins={"7": "ai"})
        self.assertTrue(self._row(7)["can_revert"])

    def test_multi_plane_save_keeps_the_id_proposed(self):
        for z in (0, 1, 2, 3):
            self._put(z, 9, origins={"9": "tracking"})
        self.assertEqual(self._state(9), ("proposed", "tracking"))

    def test_without_origins_a_new_id_is_still_edited_manual(self):
        self._put(1, 11)
        self.assertEqual(self._state(11), ("edited", "manual"))

    def test_an_existing_edited_label_is_not_reclassified(self):
        self._put(1, 12)
        self._put(2, 12, origins={"12": "split"})
        self.assertEqual(self._state(12), ("edited", "manual"))

    def test_a_proposed_label_edited_in_a_later_save_becomes_edited(self):
        self._put(1, 13, origins={"13": "watershed"})
        self._put(2, 13)  # a later save without the origin: a human edit
        self.assertEqual(self._state(13), ("edited", "watershed"))

    def test_a_different_origin_does_not_keep_it_proposed(self):
        self._put(1, 14, origins={"14": "split"})
        self._put(2, 14, origins={"14": "ai"})
        self.assertEqual(self._state(14)[0], "edited")

    def test_verified_label_is_still_locked(self):
        self._put(1, 15)
        res = self.client_.post(
            f"/api/tasks/{self.task.id}/labels/15/lifecycle/",
            {"action": "verify"}, format="json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        res = self._put(1, 15, origins={"15": "ai"}, box=(10, 14, 10, 14), expect=409)
        self.assertEqual(res.json()["reason"], "verified_label_locked")
        self.assertEqual(self._state(15)[0], "verified")

    def test_unknown_origin_is_rejected(self):
        self._put(1, 16, origins={"16": "manual"}, expect=400)
        self._put(1, 16, origins={"16": "magic"}, expect=400)
        self._put(1, 16, origins={"abc": "ai"}, expect=400)
        self._put(1, 16, origins=["ai"], expect=400)
        self.assertIsNone(self._row(16))  # nothing was written

    def test_origin_for_an_id_not_on_the_plane_is_ignored(self):
        self._put(1, 17, origins={"17": "ai", "99": "split"})
        self.assertEqual(self._state(17), ("proposed", "ai"))
        self.assertIsNone(self._row(99))

    # A Save with several pending planes goes out as one batch PUT
    # (``slices``); each plane carries the origins of the new ids on it.
    def _batch(self, planes, expect=200):
        revision = self.client_.get(
            f"/api/tasks/{self.task.id}/label-ids/?axis=z&index=0"
        ).json()["revision"]
        slices = []
        for z, label_id, origins in planes:
            arr = self._plane(z)
            arr[0:4, 0:4] = label_id
            plane = {"index": z, "runs": encode_label_rle(arr), "roi_only": False}
            if origins is not None:
                plane["new_label_origins"] = origins
            slices.append(plane)
        res = self.client_.put(
            f"/api/tasks/{self.task.id}/label-ids/",
            {"axis": "z", "shape": [SHAPE[1], SHAPE[2]], "slices": slices,
             "origin": "manual", "expected_revision": revision},
            format="json",
        )
        self.assertEqual(res.status_code, expect, res.content)
        return res

    def test_batch_save_registers_tool_origins_per_plane(self):
        self._batch([(z, 21, {"21": "tracking"}) for z in (0, 1, 2)])
        self.assertEqual(self._state(21), ("proposed", "tracking"))

    def test_batch_save_without_origins_is_still_edited_manual(self):
        self._batch([(0, 22, None), (1, 22, None)])
        self.assertEqual(self._state(22), ("edited", "manual"))

    def test_batch_save_rejects_malformed_origins_before_writing(self):
        self._batch([(0, 23, {"23": "ai"}), (1, 23, {"23": "magic"})], expect=400)
        self.assertIsNone(self._row(23))
