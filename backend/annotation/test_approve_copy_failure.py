"""A failed copy of the approved label leaves nothing behind.

Approving copies the submitted label (about 2 GB on production) into the
dataset's ``approved/`` folder through a temporary file. When the copy
itself failed — production's disk filled up on 2026-11-06 — the partial
temporary file stayed there and made the disk fuller still.
"""

import errno
from unittest import mock

from django.test import TestCase

from annotation.label_paths import approved_label_rel_path
from annotation.models import AnnotationSubmission
from annotation.services import approve_submission
from annotation.test_dual_submission_channels import (
    DUAL_CHANNEL_SETTINGS,
    DualChannelFixtureMixin,
)
from annotation.visualization.slice_io import resolve_path
from core.choices import SubmissionReviewStatus


def _disk_fills_up(source, target, *args, **kwargs):
    target.write(source.read(16))
    raise OSError(errno.ENOSPC, "No space left on device")


@DUAL_CHANNEL_SETTINGS
class ApproveCopyFailureTests(DualChannelFixtureMixin, TestCase):
    def setUp(self):
        self.build()

    def test_failed_copy_removes_the_partial_temporary_file(self):
        online, _offline = self.submit_both()
        approved_dir = resolve_path(approved_label_rel_path(self.volume, online)).parent
        before = set(approved_dir.iterdir()) if approved_dir.exists() else set()
        label_before = self.volume.label_location

        with mock.patch("shutil.copyfileobj", side_effect=_disk_fills_up):
            with self.assertRaises(OSError):
                approve_submission(online, reviewer=self.manager)

        after = set(approved_dir.iterdir()) if approved_dir.exists() else set()
        self.assertEqual(after - before, set(), "partial copy left in approved/")
        self.volume.refresh_from_db()
        self.assertEqual(self.volume.label_location, label_before)
        self.assertEqual(
            AnnotationSubmission.objects.get(pk=online.pk).review_status,
            SubmissionReviewStatus.PENDING,
        )

    def test_successful_copy_still_installs_the_label(self):
        online, _offline = self.submit_both()
        approved_dir = resolve_path(approved_label_rel_path(self.volume, online)).parent
        before = set(approved_dir.iterdir()) if approved_dir.exists() else set()
        approve_submission(online, reviewer=self.manager)
        self.volume.refresh_from_db()
        installed = resolve_path(self.volume.label_location)
        self.assertTrue(installed.exists())
        self.assertEqual(set(approved_dir.iterdir()) - before, {installed})
