"""Read-only usage statistics: who did how much, per project and in total.

Backs ``manage.py usage_report`` (see ``docs/operations/usage-report.md``).
Everything here only reads: the command wraps it in
:func:`read_only_transaction`, so a write would fail at the database, and
label files are opened read-only (``slice_io._open_volume``) only with
``--count-instances``.

Scope rules (also in the docs):

* ``projects`` limits everything to those projects.
* ``exclude_users`` drops tasks assigned to those users, and every
  submission, review, comment, hard case, message and work interval they
  authored.
* ``since``/``until`` (``since`` inclusive, ``until`` exclusive) limit the
  *events*: submissions, review decisions, comments, hard cases, messages and
  work time (clipped to the window). Task status counts and the volume list
  describe the state of the database as it is.
"""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime

from django.db import connections, transaction

from core.choices import HardCaseStatus, ReviewDecision, TaskStatus

from . import timing
from .models import (
    AnnotationSubmission,
    AnnotationTask,
    HardCase,
    HardCaseMessage,
    ReviewLabelComment,
    ReviewRecord,
    WorkInterval,
)

TASK_STATUSES = [
    TaskStatus.UNASSIGNED, TaskStatus.ASSIGNED, TaskStatus.IN_PROGRESS,
    TaskStatus.SUBMITTED, TaskStatus.REVISION_REQUESTED, TaskStatus.REJECTED,
    TaskStatus.APPROVED,
]
DECISIONS = [ReviewDecision.APPROVED, ReviewDecision.REJECTED, ReviewDecision.REVISION_REQUESTED]


@contextmanager
def read_only_transaction(using: str = "default"):
    """A transaction the database itself refuses to write in, always rolled back.

    PostgreSQL: ``SET TRANSACTION READ ONLY`` (switching *to* read-only is
    allowed at any point, also inside a test's outer transaction). SQLite:
    ``PRAGMA query_only``. Any other backend is refused rather than run
    unprotected.
    """
    connection = connections[using]
    with transaction.atomic(using=using):
        vendor = connection.vendor
        with connection.cursor() as cursor:
            if vendor == "postgresql":
                cursor.execute("SET TRANSACTION READ ONLY")
            elif vendor == "sqlite":
                cursor.execute("PRAGMA query_only = ON")
            else:
                raise RuntimeError(f"No read-only mode known for database {vendor!r}.")
        try:
            yield
        finally:
            if vendor == "sqlite":
                with connection.cursor() as cursor:
                    cursor.execute("PRAGMA query_only = OFF")
            transaction.set_rollback(True, using=using)


# --- helpers ------------------------------------------------------------------

def describe(values) -> dict:
    """n, median, quartiles, min and max (None when empty)."""
    values = sorted(v for v in values if v is not None)
    if not values:
        return {"n": 0, "median": None, "q1": None, "q3": None, "min": None, "max": None}
    if len(values) == 1:
        q1 = q3 = values[0]
    else:
        q1, _q2, q3 = statistics.quantiles(values, n=4, method="inclusive")
    return {
        "n": len(values),
        "median": statistics.median(values),
        "q1": q1,
        "q3": q3,
        "min": values[0],
        "max": values[-1],
    }


def _in_window(qs, field_name: str, since, until):
    if since is not None:
        qs = qs.filter(**{f"{field_name}__gte": since})
    if until is not None:
        qs = qs.filter(**{f"{field_name}__lt": until})
    return qs


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def count_instances(volume) -> int | None:
    """Distinct non-zero ids in the volume's official label, slab by slab so a
    large volume is never read into memory at once. ``None`` without a label."""
    import numpy as np

    from .visualization.slice_io import _open_volume, resolve_path

    location = volume.label_location
    if not location:
        return None
    path = resolve_path(location)
    if not path.exists():
        return None
    arr = _open_volume(path)
    depth = int(arr.shape[0])
    plane = max(1, int(arr.shape[1]) * int(arr.shape[2]))
    step = max(1, 64_000_000 // plane)  # ~64 M voxels per slab
    ids: set[int] = set()
    for start in range(0, depth, step):
        ids.update(int(v) for v in np.unique(np.asarray(arr[start:start + step])))
    ids.discard(0)
    return len(ids)


# --- accumulation -------------------------------------------------------------

@dataclass
class _Bucket:
    """Raw facts for one project; summaries (and the pooled total) come from these."""

    task_status: Counter = field(default_factory=Counter)
    task_ids: set = field(default_factory=set)
    volumes: dict = field(default_factory=dict)  # id -> row, volumes with tasks
    registered_volumes: set = field(default_factory=set)  # every volume in the project
    submission_times: list = field(default_factory=list)
    rounds: Counter = field(default_factory=Counter)  # task id -> rounds
    decisions: Counter = field(default_factory=Counter)
    wait_hours: list = field(default_factory=list)
    label_comments: int = 0
    hard_cases: int = 0
    hard_cases_resolved: int = 0
    hard_case_categories: Counter = field(default_factory=Counter)
    hard_case_messages: int = 0
    work_seconds: dict = field(default_factory=dict)  # task id -> seconds
    untracked_tasks: int = 0
    annotators: set = field(default_factory=set)
    managers: set = field(default_factory=set)

    def merge(self, other: "_Bucket") -> None:
        self.task_status.update(other.task_status)
        self.task_ids |= other.task_ids
        self.volumes.update(other.volumes)
        self.registered_volumes |= other.registered_volumes
        self.submission_times += other.submission_times
        self.rounds.update(other.rounds)
        self.decisions.update(other.decisions)
        self.wait_hours += other.wait_hours
        self.label_comments += other.label_comments
        self.hard_cases += other.hard_cases
        self.hard_cases_resolved += other.hard_cases_resolved
        self.hard_case_categories.update(other.hard_case_categories)
        self.hard_case_messages += other.hard_case_messages
        self.work_seconds.update(other.work_seconds)
        self.untracked_tasks += other.untracked_tasks
        self.annotators |= other.annotators
        self.managers |= other.managers

    def summary(self, *, with_volume_rows: bool) -> dict:
        rounds_hist = Counter(self.rounds.values())
        instances = [v["instances"] for v in self.volumes.values() if v["instances"] is not None]
        volumes = {
            "count": len(self.volumes),
            "registered": len(self.registered_volumes),
            "instances_total": sum(instances) if instances else None,
            "volumes_with_instance_count": len(instances),
        }
        if with_volume_rows:
            volumes["items"] = sorted(self.volumes.values(), key=lambda v: v["id"])
        times = sorted(self.submission_times)
        return {
            "period": {
                "first_submission_at": _iso(times[0]) if times else None,
                "last_submission_at": _iso(times[-1]) if times else None,
            },
            "tasks": {
                "total": len(self.task_ids),
                "by_status": {str(s): self.task_status.get(str(s), 0) for s in TASK_STATUSES},
            },
            "volumes": volumes,
            "submissions": {
                "total": len(self.submission_times),
                "rounds_per_task": {str(k): rounds_hist[k] for k in sorted(rounds_hist)},
                "tasks_without_submission": len(self.task_ids) - len(self.rounds),
            },
            "review_decisions": {
                **{str(d): self.decisions.get(str(d), 0) for d in DECISIONS},
                "total": sum(self.decisions.values()),
            },
            "label_comments": self.label_comments,
            "hard_cases": {
                "created": self.hard_cases,
                "resolved": self.hard_cases_resolved,
                "open": self.hard_cases - self.hard_cases_resolved,
                "messages": self.hard_case_messages,
                "by_category": dict(sorted(self.hard_case_categories.items())),
            },
            "time": {
                "annotator_work_seconds": sum(self.work_seconds.values()),
                "work_seconds_per_task": describe(
                    [s for s in self.work_seconds.values() if s > 0]
                ),
                "untracked_tasks": self.untracked_tasks,
                "review_wait_hours": describe(self.wait_hours),
            },
            "people": {"annotators": len(self.annotators), "managers": len(self.managers)},
        }


def _work_seconds(task_ids, *, exclude_ids, since, until) -> dict[int, int]:
    """Measured time per task: union per annotator (two tabs count once), summed
    over annotators, clipped to the window. Same rules as ``timing.task_time``."""
    qs = timing._interval_queryset(task_id__in=list(task_ids)).only(
        "id", "task_id", "actor_id", "started_at", "ended_at",
        "session__last_heartbeat_at", "session__started_at",
    )
    if exclude_ids:
        qs = qs.exclude(actor_id__in=exclude_ids)
    if until is not None:
        qs = qs.filter(started_at__lt=until)
    by_task: dict[int, list] = defaultdict(list)
    for interval in qs:
        by_task[interval.task_id].append(interval)
    result = {}
    for task_id, intervals in by_task.items():
        total = 0
        for spans in timing._spans_by_actor(intervals).values():
            clipped = []
            for start, end in spans:
                if since is not None:
                    start = max(start, since)
                if until is not None:
                    end = min(end, until)
                clipped.append((start, end))
            total += timing.union_seconds(clipped)
        result[task_id] = total
    return result


def build_usage_report(
    *,
    project_ids=None,
    since=None,
    until=None,
    exclude_user_ids=(),
    count_volume_instances: bool = False,
) -> dict:
    exclude = set(exclude_user_ids)
    tasks = AnnotationTask.objects.select_related("project", "volume")
    if project_ids:
        tasks = tasks.filter(project_id__in=project_ids)
    if exclude:
        tasks = tasks.exclude(assigned_to_id__in=exclude)
    tasks = list(tasks.order_by("project_id", "id"))
    task_project = {t.id: t.project_id for t in tasks}
    task_ids = set(task_project)

    buckets: dict[int, _Bucket] = defaultdict(_Bucket)
    titles: dict[int, str] = {}
    instance_cache: dict[int, int | None] = {}
    for task in tasks:
        bucket = buckets[task.project_id]
        titles[task.project_id] = task.project.title
        bucket.task_ids.add(task.id)
        bucket.task_status[task.status] += 1
        if not timing.task_is_eligible(task):
            bucket.untracked_tasks += 1
        volume = task.volume
        if volume.id not in bucket.volumes:
            if count_volume_instances and volume.id not in instance_cache:
                try:
                    instance_cache[volume.id] = count_instances(volume)
                except Exception:  # unreadable file: report, do not abort
                    instance_cache[volume.id] = None
            bucket.volumes[volume.id] = {
                "id": volume.id,
                "name": volume.name,
                "shape_zyx": [volume.shape_z, volume.shape_y, volume.shape_x],
                "voxel_size_zyx_um": [volume.voxel_size_z, volume.voxel_size_y,
                                      volume.voxel_size_x],
                "instances": instance_cache.get(volume.id) if count_volume_instances else None,
            }

    from volumes.models import Volume

    for volume_id, project_id in Volume.objects.filter(
        project_id__in=list(buckets)
    ).values_list("id", "project_id"):
        buckets[project_id].registered_volumes.add(volume_id)

    def by_task(qs, field_name):
        qs = qs.filter(task_id__in=task_ids)
        if exclude:
            qs = qs.exclude(**{f"{field_name}__in": exclude})
        return qs

    submissions = _in_window(
        by_task(AnnotationSubmission.objects.all(), "annotator_id"), "submitted_at", since, until
    ).values_list("task_id", "annotator_id", "submitted_at")
    for task_id, annotator_id, submitted_at in submissions:
        bucket = buckets[task_project[task_id]]
        bucket.submission_times.append(submitted_at)
        bucket.rounds[task_id] += 1
        if annotator_id is not None:
            bucket.annotators.add(annotator_id)

    reviews = _in_window(
        by_task(ReviewRecord.objects.all(), "reviewer_id"), "reviewed_at", since, until
    ).values_list("task_id", "reviewer_id", "decision", "reviewed_at", "submission__submitted_at")
    for task_id, reviewer_id, decision, reviewed_at, submitted_at in reviews:
        bucket = buckets[task_project[task_id]]
        bucket.decisions[decision] += 1
        if reviewer_id is not None:
            bucket.managers.add(reviewer_id)
        if submitted_at is not None:
            bucket.wait_hours.append((reviewed_at - submitted_at).total_seconds() / 3600.0)

    comments = _in_window(
        by_task(ReviewLabelComment.objects.all(), "author_id"), "created_at", since, until
    ).values_list("task_id", "author_id")
    for task_id, author_id in comments:
        bucket = buckets[task_project[task_id]]
        bucket.label_comments += 1
        if author_id is not None:
            bucket.managers.add(author_id)

    cases = _in_window(
        by_task(HardCase.objects.all(), "created_by_id"), "created_at", since, until
    ).values_list("task_id", "status", "category")
    for task_id, case_status, category in cases:
        bucket = buckets[task_project[task_id]]
        bucket.hard_cases += 1
        if case_status == HardCaseStatus.RESOLVED:
            bucket.hard_cases_resolved += 1
        bucket.hard_case_categories[category or "uncategorised"] += 1

    messages = _in_window(
        HardCaseMessage.objects.filter(hard_case__task_id__in=task_ids), "created_at", since, until
    )
    if exclude:
        messages = messages.exclude(author_id__in=exclude).exclude(
            hard_case__created_by_id__in=exclude
        )
    for (task_id,) in messages.values_list("hard_case__task_id"):
        buckets[task_project[task_id]].hard_case_messages += 1

    for task_id, seconds in _work_seconds(
        task_ids, exclude_ids=exclude, since=since, until=until
    ).items():
        buckets[task_project[task_id]].work_seconds[task_id] = seconds
    work_actors = WorkInterval.objects.filter(task_id__in=task_ids)
    if exclude:
        work_actors = work_actors.exclude(actor_id__in=exclude)
    if since is not None:
        work_actors = work_actors.filter(ended_at__gt=since) | work_actors.filter(
            ended_at__isnull=True
        )
    if until is not None:
        work_actors = work_actors.filter(started_at__lt=until)
    for task_id, actor_id in work_actors.values_list("task_id", "actor_id").distinct():
        buckets[task_project[task_id]].annotators.add(actor_id)

    total = _Bucket()
    projects = []
    for project_id in sorted(buckets):
        bucket = buckets[project_id]
        total.merge(bucket)
        projects.append({
            "project_id": project_id,
            "project": titles[project_id],
            **bucket.summary(with_volume_rows=True),
        })
    return {
        "filters": {
            "projects": sorted(project_ids) if project_ids else None,
            "since": _iso(since),
            "until": _iso(until),
            "excluded_user_ids": sorted(exclude),
            "count_instances": count_volume_instances,
        },
        "voxel_size_unit": "µm",
        "projects": projects,
        "total": total.summary(with_volume_rows=False),
    }


# --- CSV ----------------------------------------------------------------------

def _flatten(prefix: str, value, out: dict) -> None:
    if isinstance(value, dict):
        for key, inner in value.items():
            _flatten(f"{prefix}.{key}" if prefix else str(key), inner, out)
    elif isinstance(value, list):
        return  # per-volume rows live in the JSON only
    else:
        out[prefix] = value


def csv_rows(report: dict) -> tuple[list[str], list[dict]]:
    """One row per project plus a ``TOTAL`` row; nested keys become ``a.b.c``."""
    rows = []
    for project in report["projects"]:
        row: dict = {}
        _flatten("", project, row)
        rows.append(row)
    total: dict = {"project_id": "", "project": "TOTAL"}
    _flatten("", report["total"], total)
    rows.append(total)
    header = ["project_id", "project"]
    for row in rows:
        for key in row:
            if key not in header:
                header.append(key)
    return header, rows
