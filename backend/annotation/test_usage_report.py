"""``manage.py usage_report``: read-only usage statistics for the paper.

A small fixture with known numbers: two projects, a few tasks and rounds,
reviews, comments, hard cases and timed work, plus a test account whose
activity ``--exclude-user`` must drop.
"""

import csv
import io
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone as dt_timezone

import numpy as np
import tifffile
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import DatabaseError
from django.test import TestCase, override_settings

from accounts.models import UserProfile
from annotation.models import (
    AnnotationSubmission,
    AnnotationTask,
    HardCase,
    HardCaseMessage,
    ReviewLabelComment,
    ReviewRecord,
    WorkInterval,
    WorkSession,
)
from annotation.usage_report import read_only_transaction
from core.choices import (
    HardCaseStatus,
    LabelType,
    ReviewDecision,
    SubmissionSource,
    TaskStatus,
    TaskType,
    UserRole,
)
from projects.services import create_project
from volumes.models import Volume

User = get_user_model()
_TMP = tempfile.mkdtemp(prefix="mito-usage-report-")
T0 = datetime(2026, 3, 2, 9, 0, tzinfo=dt_timezone.utc)


def _user(name, role):
    user = User.objects.create_user(name, password="x")
    UserProfile.objects.filter(user=user).update(role=role)
    return User.objects.get(pk=user.pk)


@override_settings(MITO_DATA_ROOT=_TMP, MEDIA_ROOT=_TMP)
class UsageReportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.mgr = _user("ur_mgr", UserRole.MANAGER)
        cls.ann_a = _user("ur_alice", UserRole.ANNOTATOR)
        cls.ann_b = _user("ur_bob", UserRole.ANNOTATOR)
        cls.tester = _user("ur_tester", UserRole.ANNOTATOR)

        cls.p1 = create_project(title="Usage P1", created_by=cls.mgr, reviewed=True)
        cls.p2 = create_project(title="Usage P2", created_by=cls.mgr, reviewed=True)

        os.makedirs(os.path.join(_TMP, "labels"), exist_ok=True)
        label = np.zeros((4, 6, 6), dtype=np.uint16)
        label[0, 0, 0] = 3
        label[1, 1, 1] = 7
        label[3, 5, 5] = 9  # three instances, one only in the last slab
        tifffile.imwrite(os.path.join(_TMP, "labels", "v1.tif"), label)

        cls.v1 = cls._volume(cls.p1, "v1", (4, 6, 6), label_path="labels/v1.tif")
        cls.v2 = cls._volume(cls.p1, "v2", (8, 16, 16))
        cls.v3 = cls._volume(cls.p2, "v3", (2, 2, 2))
        cls._volume(cls.p1, "untasked", (2, 2, 2))

        # P1/T1: alice, two rounds (revision requested, then approved).
        cls.t1 = cls._task(cls.p1, cls.v1, cls.ann_a, TaskStatus.APPROVED)
        s1 = cls._submit(cls.t1, cls.ann_a, T0)
        cls._review(s1, ReviewDecision.REVISION_REQUESTED, T0 + timedelta(hours=2))
        s2 = cls._submit(cls.t1, cls.ann_a, T0 + timedelta(days=1))
        cls._review(s2, ReviewDecision.APPROVED, T0 + timedelta(days=1, hours=4))
        for label_id, body in ((3, "split this"), (7, "merge that")):
            ReviewLabelComment.objects.create(
                submission=s1, task=cls.t1, label_id=label_id, body=body, author=cls.mgr
            )
        # 1 h of work, plus a 30 min interval from a second tab that overlaps it
        # by 15 min: the union is 1 h 15 min, not 1 h 30 min.
        cls._work(cls.t1, cls.ann_a, T0 - timedelta(hours=1), T0)
        cls._work(cls.t1, cls.ann_a, T0 - timedelta(minutes=15), T0 + timedelta(minutes=15))

        # P1/T2: bob, one round, rejected after 6 h.
        cls.t2 = cls._task(cls.p1, cls.v2, cls.ann_b, TaskStatus.REJECTED)
        s3 = cls._submit(cls.t2, cls.ann_b, T0 + timedelta(days=2))
        cls._review(s3, ReviewDecision.REJECTED, T0 + timedelta(days=2, hours=6))
        cls._work(cls.t2, cls.ann_b, T0 + timedelta(days=2, hours=-2), T0 + timedelta(days=2))

        # P1/T3: still assigned, never submitted.
        cls.t3 = cls._task(cls.p1, cls.v2, cls.ann_b, TaskStatus.ASSIGNED)

        # P1/T4: the test account; everything here disappears with --exclude-user.
        cls.t4 = cls._task(cls.p1, cls.v2, cls.tester, TaskStatus.SUBMITTED)
        s4 = cls._submit(cls.t4, cls.tester, T0 + timedelta(days=3))
        cls._work(cls.t4, cls.tester, T0 + timedelta(days=3, hours=-1), T0 + timedelta(days=3))
        HardCase.objects.create(
            task=cls.t4, project=cls.p1, volume=cls.v2, label_id=1, created_by=cls.tester
        )
        assert s4

        # P1 hard cases: one resolved "needs_split" with 2 messages, one open.
        hc1 = HardCase.objects.create(
            task=cls.t1, project=cls.p1, volume=cls.v1, label_id=3,
            created_by=cls.ann_a, category="needs_split",
            status=HardCaseStatus.RESOLVED, resolved_by=cls.mgr,
        )
        HardCase.objects.create(
            task=cls.t2, project=cls.p1, volume=cls.v2, label_id=4, created_by=cls.ann_b,
        )
        for author in (cls.ann_a, cls.mgr):
            HardCaseMessage.objects.create(hard_case=hc1, author=author, body="?")

        # P2/T5: one round, still waiting for review.
        cls.t5 = cls._task(cls.p2, cls.v3, cls.ann_a, TaskStatus.SUBMITTED)
        cls._submit(cls.t5, cls.ann_a, T0 + timedelta(days=10))

    @classmethod
    def _volume(cls, project, name, shape, label_path=""):
        return Volume.objects.create(
            project=project, name=name, image_path=f"images/{name}.tif",
            label_path=label_path,
            label_type=LabelType.PROOFREAD if label_path else LabelType.NONE,
            shape_z=shape[0], shape_y=shape[1], shape_x=shape[2],
            voxel_size_z=0.03, voxel_size_y=0.008, voxel_size_x=0.008,
        )

    @classmethod
    def _task(cls, project, volume, user, status):
        return AnnotationTask.objects.create(
            project=project, volume=volume, assigned_to=user,
            z_start=0, z_end=volume.shape_z, y_end=volume.shape_y, x_end=volume.shape_x,
            task_type=TaskType.MANUAL_ANNOTATION, status=status,
        )

    @classmethod
    def _submit(cls, task, user, at):
        sub = AnnotationSubmission.objects.create(
            task=task, annotator=user, source=SubmissionSource.INAPP
        )
        AnnotationSubmission.objects.filter(pk=sub.pk).update(submitted_at=at)
        return AnnotationSubmission.objects.get(pk=sub.pk)

    @classmethod
    def _review(cls, submission, decision, at):
        record = ReviewRecord.objects.create(
            submission=submission, task=submission.task, reviewer=cls.mgr, decision=decision
        )
        ReviewRecord.objects.filter(pk=record.pk).update(reviewed_at=at)

    @classmethod
    def _work(cls, task, user, start, end):
        session = WorkSession.objects.create(task=task, actor=user, ended_at=end)
        WorkInterval.objects.create(
            session=session, task=task, volume=task.volume, actor=user,
            started_at=start, ended_at=end,
        )

    def _report(self, *args):
        out = io.StringIO()
        call_command("usage_report", *args, stdout=out)
        return out.getvalue()

    def _json(self, *args):
        return json.loads(self._report("--format", "json", *args))

    def _project(self, report, project):
        return next(p for p in report["projects"] if p["project_id"] == project.id)

    # --- per-project numbers ------------------------------------------------

    def test_project_summary_counts(self):
        report = self._json("--exclude-user", "ur_tester")
        p1 = self._project(report, self.p1)
        self.assertEqual(p1["tasks"]["total"], 3)
        self.assertEqual(
            p1["tasks"]["by_status"],
            {"unassigned": 0, "assigned": 1, "in_progress": 0, "submitted": 0,
             "revision_requested": 0, "rejected": 1, "approved": 1},
        )
        self.assertEqual(p1["volumes"]["count"], 2)  # volumes with tasks
        self.assertEqual(p1["volumes"]["registered"], 3)  # plus one never tasked
        self.assertEqual(p1["submissions"]["total"], 3)
        self.assertEqual(p1["submissions"]["rounds_per_task"], {"1": 1, "2": 1})
        self.assertEqual(p1["submissions"]["tasks_without_submission"], 1)
        self.assertEqual(
            p1["review_decisions"],
            {"approved": 1, "rejected": 1, "revision_requested": 1, "total": 3},
        )
        self.assertEqual(p1["label_comments"], 2)
        self.assertEqual(
            p1["hard_cases"],
            {"created": 2, "resolved": 1, "open": 1, "messages": 2,
             "by_category": {"needs_split": 1, "uncategorised": 1}},
        )
        self.assertEqual(p1["people"], {"annotators": 2, "managers": 1})
        self.assertEqual(p1["period"]["first_submission_at"], T0.isoformat())
        self.assertEqual(
            p1["period"]["last_submission_at"], (T0 + timedelta(days=2)).isoformat()
        )

    def test_volume_shapes_and_voxel_sizes(self):
        p1 = self._project(self._json(), self.p1)
        rows = {v["name"]: v for v in p1["volumes"]["items"]}
        self.assertEqual(rows["v2"]["shape_zyx"], [8, 16, 16])
        self.assertEqual(rows["v2"]["voxel_size_zyx_um"], [0.03, 0.008, 0.008])
        self.assertIsNone(rows["v1"]["instances"])  # not counted without the flag

    def test_count_instances_reads_the_official_label(self):
        p1 = self._project(self._json("--count-instances"), self.p1)
        rows = {v["name"]: v for v in p1["volumes"]["items"]}
        self.assertEqual(rows["v1"]["instances"], 3)
        self.assertIsNone(rows["v2"]["instances"])  # no official label
        self.assertEqual(p1["volumes"]["instances_total"], 3)

    def test_work_time_counts_overlapping_tabs_once(self):
        p1 = self._project(self._json("--exclude-user", "ur_tester"), self.p1)
        time = p1["time"]
        # alice 1 h 15 min on T1, bob 2 h on T2
        self.assertEqual(time["annotator_work_seconds"], 75 * 60 + 120 * 60)
        self.assertEqual(time["work_seconds_per_task"]["n"], 2)

    def test_review_wait_quartiles(self):
        p1 = self._project(self._json("--exclude-user", "ur_tester"), self.p1)
        wait = p1["time"]["review_wait_hours"]
        self.assertEqual(wait["n"], 3)  # 2 h, 4 h, 6 h
        self.assertEqual(wait["median"], 4.0)
        self.assertEqual(wait["q1"], 3.0)
        self.assertEqual(wait["q3"], 5.0)

    # --- totals and filters -------------------------------------------------

    def test_total_pools_projects_and_counts_people_once(self):
        report = self._json("--exclude-user", "ur_tester")
        total = report["total"]
        self.assertEqual(total["tasks"]["total"], 4)
        self.assertEqual(total["submissions"]["total"], 4)
        self.assertEqual(total["volumes"]["count"], 3)
        # alice works in both projects but is one person
        self.assertEqual(total["people"], {"annotators": 2, "managers": 1})
        self.assertEqual(
            total["period"]["last_submission_at"], (T0 + timedelta(days=10)).isoformat()
        )

    def test_excluded_user_activity_is_dropped(self):
        with_tester = self._project(self._json(), self.p1)
        self.assertEqual(with_tester["tasks"]["total"], 4)
        self.assertEqual(with_tester["submissions"]["total"], 4)
        self.assertEqual(with_tester["hard_cases"]["created"], 3)
        self.assertEqual(with_tester["people"]["annotators"], 3)

    def test_project_filter(self):
        report = self._json("--project", str(self.p2.id))
        self.assertEqual([p["project_id"] for p in report["projects"]], [self.p2.id])
        self.assertEqual(report["total"]["tasks"]["total"], 1)

    def test_since_until_window_filters_events(self):
        report = self._json(
            "--exclude-user", "ur_tester",
            "--since", (T0 + timedelta(days=1)).isoformat(),
            "--until", (T0 + timedelta(days=3)).isoformat(),
        )
        p1 = self._project(report, self.p1)
        self.assertEqual(p1["submissions"]["total"], 2)  # s2 and s3
        self.assertEqual(p1["review_decisions"]["total"], 2)
        self.assertEqual(p1["label_comments"], 0)  # written outside the window
        # bob's 2 h end exactly at the start of day 2; alice's work is before day 1
        self.assertEqual(p1["time"]["annotator_work_seconds"], 120 * 60)

    def test_csv_has_one_row_per_project_and_a_total(self):
        text = self._report("--format", "csv", "--exclude-user", "ur_tester")
        rows = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual([r["project"] for r in rows], ["Usage P1", "Usage P2", "TOTAL"])
        self.assertEqual(rows[0]["tasks.total"], "3")
        self.assertEqual(rows[0]["review_decisions.approved"], "1")
        self.assertEqual(rows[2]["people.annotators"], "2")

    def test_csv_can_be_converted_from_a_saved_json_report(self):
        path = os.path.join(_TMP, "saved-report.json")
        with open(path, "w") as handle:
            handle.write(self._report("--format", "json", "--exclude-user", "ur_tester"))
        direct = self._report("--format", "csv", "--exclude-user", "ur_tester")
        converted = self._report("--from-json", path, "--format", "csv")
        self.assertEqual(converted, direct)

    def test_unknown_excluded_user_is_an_error(self):
        from django.core.management import CommandError

        with self.assertRaises(CommandError):
            self._report("--exclude-user", "nobody_here")

    # --- read only ----------------------------------------------------------

    def test_read_only_transaction_refuses_writes(self):
        with self.assertRaises(DatabaseError):
            with read_only_transaction():
                AnnotationTask.objects.filter(pk=self.t1.pk).update(status=TaskStatus.UNASSIGNED)
        self.t1.refresh_from_db()
        self.assertEqual(self.t1.status, TaskStatus.APPROVED)

    def test_report_changes_nothing(self):
        before = (
            AnnotationTask.objects.count(), AnnotationSubmission.objects.count(),
            WorkInterval.objects.count(), HardCase.objects.count(),
        )
        label = os.path.join(_TMP, "labels", "v1.tif")
        mtime = os.stat(label).st_mtime_ns
        self._report("--format", "json", "--count-instances")
        after = (
            AnnotationTask.objects.count(), AnnotationSubmission.objects.count(),
            WorkInterval.objects.count(), HardCase.objects.count(),
        )
        self.assertEqual(before, after)
        self.assertEqual(os.stat(label).st_mtime_ns, mtime)
