"""Task list/detail refuse users outside the project with 403, not a 500.

``ProjectTasksView`` and ``TaskDetailView`` raise ``PermissionDenied`` for a
user who may not see the project or task; DRF turns that into a 403.
"""

import os
import tempfile

import numpy as np
import tifffile
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import AnnotatorProfile, UserProfile
from annotation.models import AnnotationTask
from core.choices import LabelType, TaskStatus, TaskType, UserRole
from projects.services import create_project
from volumes.models import Volume

User = get_user_model()
_TMP = tempfile.mkdtemp(prefix="mito-task-view-permissions-")


@override_settings(MITO_DATA_ROOT=_TMP, MEDIA_ROOT=_TMP)
class TaskViewPermissionTests(TestCase):
    def setUp(self):
        self.manager = self._user("tvp_mgr", UserRole.MANAGER)
        self.annotator = self._user("tvp_ann", UserRole.ANNOTATOR)
        self.outsider = self._user("tvp_out", UserRole.ANNOTATOR)
        self.project = create_project(title="TVP", created_by=self.manager, reviewed=True)
        rel = "images/tvp.tif"
        os.makedirs(os.path.join(_TMP, "images"), exist_ok=True)
        tifffile.imwrite(os.path.join(_TMP, rel), np.zeros((2, 4, 4), dtype=np.uint8))
        volume = Volume.objects.create(
            project=self.project, name="tvp", image_path=rel, label_type=LabelType.NONE,
            shape_z=2, shape_y=4, shape_x=4,
        )
        self.task = AnnotationTask.objects.create(
            project=self.project, volume=volume, assigned_to=self.annotator,
            z_start=0, z_end=2, y_end=4, x_end=4,
            task_type=TaskType.MANUAL_ANNOTATION, status=TaskStatus.ASSIGNED,
        )

    def _user(self, name, role):
        user = User.objects.create_user(name, password="x")
        UserProfile.objects.filter(user=user).update(role=role)
        if role == UserRole.ANNOTATOR:
            AnnotatorProfile.objects.create(user=user, is_active_annotator=True)
        return User.objects.get(pk=user.pk)

    def _get(self, user, url):
        client = APIClient()
        client.force_authenticate(user=user)
        return client.get(url)

    def test_outsider_gets_403_for_the_project_task_list(self):
        response = self._get(self.outsider, f"/api/projects/{self.project.id}/tasks/")
        self.assertEqual(response.status_code, 403, response.content)

    def test_outsider_gets_403_for_a_task(self):
        response = self._get(self.outsider, f"/api/tasks/{self.task.id}/")
        self.assertEqual(response.status_code, 403, response.content)

    def test_assignee_still_reads_the_task(self):
        response = self._get(self.annotator, f"/api/tasks/{self.task.id}/")
        self.assertEqual(response.status_code, 200, response.content)
