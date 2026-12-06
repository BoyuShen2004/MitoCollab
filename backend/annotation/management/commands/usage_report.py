"""``manage.py usage_report`` — read-only usage statistics, as JSON or CSV.

Runs inside a read-only database transaction and only reads label files
(with ``--count-instances``). Output goes to stdout. Intended to be pointed at
a restored copy of a deployment's database; see
``docs/operations/usage-report.md``.
"""

import csv
import json
from datetime import datetime, time

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from annotation.usage_report import build_usage_report, csv_rows, read_only_transaction


def _parse_when(raw: str) -> datetime:
    """``YYYY-MM-DD`` (midnight, server time zone) or an ISO 8601 datetime."""
    try:
        value = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise CommandError(f"Not a date or ISO datetime: {raw!r}") from exc
    if len(raw) == 10:  # a bare date
        value = datetime.combine(value.date(), time.min)
    if timezone.is_naive(value):
        value = timezone.make_aware(value)
    return value


class Command(BaseCommand):
    help = "Read-only usage statistics per project and in total (JSON or CSV on stdout)."

    # Pointing the command at a restored snapshot database is the intended
    # use; deployment identity checks would rightly object to that pairing,
    # and the command needs none of them.
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--project", action="append", type=int, default=[],
                            metavar="ID", help="limit to this project id (repeatable)")
        parser.add_argument("--since", help="events on or after this date/datetime")
        parser.add_argument("--until", help="events before this date/datetime")
        parser.add_argument("--exclude-user", action="append", default=[],
                            metavar="USERNAME",
                            help="drop this account's tasks and activity (repeatable)")
        parser.add_argument("--format", choices=["json", "csv"], default="json")
        parser.add_argument("--count-instances", action="store_true",
                            help="count distinct ids in each volume's official label (slow)")
        parser.add_argument("--from-json", metavar="PATH",
                            help="convert a report written earlier with --format json "
                                 "instead of querying the database (e.g. to CSV)")

    def handle(self, *args, **options):
        if options["from_json"]:
            with open(options["from_json"], encoding="utf-8") as handle:
                self._emit(json.load(handle), options["format"])
            return

        since = _parse_when(options["since"]) if options["since"] else None
        until = _parse_when(options["until"]) if options["until"] else None
        if since and until and since >= until:
            raise CommandError("--since must be before --until.")

        with read_only_transaction():
            User = get_user_model()
            names = options["exclude_user"]
            found = dict(
                User.objects.filter(username__in=names).values_list("username", "id")
            )
            missing = sorted(set(names) - set(found))
            if missing:
                raise CommandError(f"Unknown user(s) for --exclude-user: {', '.join(missing)}")
            report = build_usage_report(
                project_ids=options["project"] or None,
                since=since,
                until=until,
                exclude_user_ids=found.values(),
                count_volume_instances=options["count_instances"],
            )
        report["filters"]["excluded_usernames"] = sorted(names)
        report["generated_at"] = timezone.now().isoformat()
        self._emit(report, options["format"])

    def _emit(self, report, fmt):
        if fmt == "json":
            self.stdout.write(json.dumps(report, indent=2, ensure_ascii=False))
            return
        header, rows = csv_rows(report)
        writer = csv.DictWriter(self.stdout, fieldnames=header, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
