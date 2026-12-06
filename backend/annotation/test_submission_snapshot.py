"""Reviewers read the submitted snapshot, not the live working draft.

An in-app submit copies the working label into an immutable
``online-snapshot-<id>.tif`` and approval installs exactly that file. The
annotator may keep painting after submitting, so any review surface that read
the working copy would show the manager something other than what they were
approving. ``?submission=<id>`` on the label read endpoints selects the
snapshot; every write refuses the parameter.
"""

import os
import tempfile

import numpy as np
import tifffile
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import AnnotatorProfile, UserProfile
from annotation.label_paths import working_label_rel_path
from annotation.models import AnnotationSubmission, AnnotationTask
from annotation.services import approve_submission
from annotation.visualization import slice_io
from annotation.visualization.slice_io import encode_label_rle
from core.choices import LabelType, TaskStatus, TaskType, UserRole
from projects.services import create_project
from volumes.models import Volume

User = get_user_model()
_TMP = tempfile.mkdtemp(prefix="mito-submission-snapshot-")

SHAPE = (4, 8, 8)


def _ids_from_runs(response_json):
    """Decode a label-ids RLE payload back into the set of ids it contains."""
    ids = set()
    for run in response_json["runs"]:
        value = int(run[0])
        if value:
            ids.add(value)
    return ids


@override_settings(MITO_DATA_ROOT=_TMP, MEDIA_ROOT=_TMP)
class SubmissionSnapshotReadTests(TestCase):
    def setUp(self):
        slice_io.clear_caches()
        self.manager = self._user("ss_mgr", UserRole.MANAGER)
        self.annotator = self._user("ss_ann", UserRole.ANNOTATOR, annotator=True)
        self.outsider = self._user("ss_out", UserRole.ANNOTATOR, annotator=True)

        self.project = create_project(title="SS", created_by=self.manager, reviewed=True)
        self.volume = self._volume("ss_a")
        self.task = self._task(self.volume)
        self._write_working({5})

    # --- fixtures -----------------------------------------------------------

    def _user(self, name, role, annotator=False):
        user = User.objects.create_user(name, password="x")
        UserProfile.objects.filter(user=user).update(role=role)
        if annotator:
            AnnotatorProfile.objects.create(user=user, is_active_annotator=True)
        return User.objects.get(pk=user.pk)

    def _volume(self, name):
        rel = f"images/{name}.tif"
        path = os.path.join(_TMP, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tifffile.imwrite(path, np.full(SHAPE, 100, dtype=np.uint8))
        return Volume.objects.create(
            project=self.project, name=name, image_path=rel,
            label_type=LabelType.NONE, shape_z=4, shape_y=8, shape_x=8,
        )

    def _task(self, volume):
        return AnnotationTask.objects.create(
            project=self.project, volume=volume, assigned_to=self.annotator,
            z_start=0, z_end=4, y_end=8, x_end=8,
            task_type=TaskType.MANUAL_ANNOTATION, status=TaskStatus.ASSIGNED,
        )

    def _write_working(self, ids, volume=None):
        """Replace the working copy wholesale: one 2x2 block per id on z=0."""
        volume = volume or self.volume
        path = os.path.join(_TMP, working_label_rel_path(volume))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        mask = np.zeros(SHAPE, dtype=np.uint16)
        for offset, label_id in enumerate(sorted(ids)):
            mask[0, 0:2, offset * 2 : offset * 2 + 2] = label_id
        tifffile.imwrite(path, mask)
        slice_io.clear_caches()
        from annotation.cellable_port import labels_3d

        labels_3d.forget_summary(path)
        return path

    def _client(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    def _submit(self, task=None):
        task = task or self.task
        response = self._client(self.annotator).post(
            f"/api/tasks/{task.id}/submit-inapp/", {}, format="json"
        )
        self.assertEqual(response.status_code, 201, response.content)
        return AnnotationSubmission.objects.filter(task=task).latest("id")

    def _label_ids(self, user, submission=None):
        query = f"&submission={submission.id}" if submission else ""
        return self._client(user).get(
            f"/api/tasks/{self.task.id}/label-ids/?axis=z&index=0{query}"
        )

    # --- A vs B -------------------------------------------------------------

    def test_snapshot_reads_submitted_version_while_working_reads_current(self):
        submission = self._submit()  # A: label 5
        self._write_working({7, 9})  # B: labels 7 and 9

        snapshot = self._label_ids(self.manager, submission)
        working = self._label_ids(self.manager)
        self.assertEqual(snapshot.status_code, 200, snapshot.content)
        self.assertEqual(_ids_from_runs(snapshot.json()), {5})
        self.assertEqual(_ids_from_runs(working.json()), {7, 9})

        state = self._client(self.manager).get(
            f"/api/tasks/{self.task.id}/label-state/?submission={submission.id}"
        )
        self.assertEqual(state.status_code, 200)
        self.assertEqual(state.json()["max_label_id"], 5)
        working_state = self._client(self.manager).get(
            f"/api/tasks/{self.task.id}/label-state/"
        )
        self.assertEqual(working_state.json()["max_label_id"], 9)

        summary = self._client(self.manager).get(
            f"/api/tasks/{self.task.id}/labels-summary/?submission={submission.id}"
        )
        self.assertEqual(summary.status_code, 200)
        self.assertEqual([row["id"] for row in summary.json()["labels"]], [5])
        self.assertEqual(summary.json()["labels"][0]["voxel_count"], 4)

    def test_snapshot_mesh_and_region_read_the_snapshot(self):
        submission = self._submit()
        self._write_working({7})
        mesh = self._client(self.manager).post(
            f"/api/tasks/{self.task.id}/labels-3d-mesh/?submission={submission.id}",
            {"labels": [5]},
            format="json",
        )
        self.assertEqual(mesh.status_code, 200, mesh.content)
        region = self._client(self.manager).get(
            f"/api/tasks/{self.task.id}/region-label-ids/?submission={submission.id}"
        )
        self.assertEqual(region.status_code, 200)
        self.assertEqual(region.json(), {"has_region": False, "ids": []})

    def test_snapshot_mesh_focus_lists_neighbours_from_the_snapshot(self):
        import struct

        self._write_working({5, 6})  # 5 and 6 touch in the submitted version
        submission = self._submit()
        self._write_working({5})  # the working copy has since lost 6
        url = f"/api/tasks/{self.task.id}/labels-3d-mesh/"
        body = {"labels": [5], "detail": [5], "neighbors_of": 5}

        def neighbours(response):
            self.assertEqual(response.status_code, 200, response.content)
            count = struct.unpack("<IIII", response.content[:16])[3]
            tail = response.content[len(response.content) - 8 * count:] if count else b""
            return [struct.unpack("<if", tail[i:i + 8])[0] for i in range(0, len(tail), 8)]

        client = self._client(self.manager)
        snapshot = client.post(f"{url}?submission={submission.id}", body, format="json")
        self.assertEqual(neighbours(snapshot), [6])
        self.assertEqual(neighbours(client.post(url, body, format="json")), [])

    def test_lifecycle_state_is_frozen_at_submit(self):
        verify = self._client(self.annotator).post(
            f"/api/tasks/{self.task.id}/labels/5/lifecycle/",
            {"action": "verify"},
            format="json",
        )
        self.assertEqual(verify.status_code, 200, verify.content)
        submission = self._submit()
        unverify = self._client(self.annotator).post(
            f"/api/tasks/{self.task.id}/labels/5/lifecycle/",
            {"action": "unverify"},
            format="json",
        )
        self.assertEqual(unverify.status_code, 200, unverify.content)

        body = self._client(self.manager).get(
            f"/api/tasks/{self.task.id}/labels-summary/?submission={submission.id}"
        ).json()
        self.assertEqual(body["state_source"], "submission")
        self.assertEqual(body["labels"][0]["state"], "verified")
        working = self._client(self.manager).get(
            f"/api/tasks/{self.task.id}/labels-summary/"
        ).json()
        self.assertEqual(working["labels"][0]["state"], "edited")

    def test_submission_without_frozen_state_reports_current_state(self):
        submission = self._submit()
        from annotation.submission_snapshot import snapshot_metadata_path

        os.remove(snapshot_metadata_path(submission))
        body = self._client(self.manager).get(
            f"/api/tasks/{self.task.id}/labels-summary/?submission={submission.id}"
        ).json()
        self.assertEqual(body["state_source"], "current")

    # --- who may read -------------------------------------------------------

    def test_task_annotator_may_read_their_snapshot(self):
        submission = self._submit()
        self.assertEqual(self._label_ids(self.annotator, submission).status_code, 200)

    def test_unrelated_user_cannot_read_snapshot(self):
        submission = self._submit()
        response = self._label_ids(self.outsider, submission)
        self.assertEqual(response.status_code, 403)

    def test_submission_from_another_task_is_refused(self):
        other_volume = self._volume("ss_b")
        other_task = self._task(other_volume)
        self._write_working({3}, volume=other_volume)
        foreign = self._submit(other_task)
        response = self._label_ids(self.manager, foreign)
        self.assertEqual(response.status_code, 404)

    def test_malformed_submission_parameter_is_refused(self):
        response = self._client(self.manager).get(
            f"/api/tasks/{self.task.id}/label-ids/?axis=z&index=0&submission=abc"
        )
        self.assertEqual(response.status_code, 400)

    # --- writes refuse a snapshot --------------------------------------------

    def test_writes_refuse_the_submission_parameter(self):
        submission = self._submit()
        plane = np.zeros((8, 8), dtype=np.uint16)
        put = self._client(self.annotator).put(
            f"/api/tasks/{self.task.id}/label-ids/?submission={submission.id}",
            {"axis": "z", "index": 0, "shape": [8, 8], "runs": encode_label_rle(plane)},
            format="json",
        )
        self.assertEqual(put.status_code, 400, put.content)
        lifecycle = self._client(self.annotator).post(
            f"/api/tasks/{self.task.id}/labels/5/lifecycle/?submission={submission.id}",
            {"action": "verify"},
            format="json",
        )
        self.assertEqual(lifecycle.status_code, 400)
        # Nothing was written: the working copy still holds label 5.
        self.assertEqual(_ids_from_runs(self._label_ids(self.annotator).json()), {5})

    # --- the decision is bound to the snapshot -------------------------------

    def test_approve_installs_the_submitted_snapshot_not_the_later_draft(self):
        submission = self._submit()  # A
        self._write_working({7, 9})  # B
        approve_submission(submission, reviewer=self.manager)
        self.volume.refresh_from_db()
        official = tifffile.imread(slice_io.resolve_path(self.volume.label_location))
        self.assertEqual(set(np.unique(official)) - {0}, {5})
