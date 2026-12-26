"""Stitching phase 6b: list the mitochondria that stop at a tile border.

Run after stitch_measure and before stitch_deliver, which needs the result.
For every measured object, finds the labels that lie on a face shared by two
tiles and face no voxel of the same object in the other tile. Writes
border_stops.csv and border_stops_run.json; measures nothing and changes no
other file. Reads only the facing planes of the tiles. See
docs/engineering/stitching.md.

    python manage.py stitch_border_stops --work stitch_p10
"""

from django.core.management.base import BaseCommand, CommandError

from annotation.stitching import StitchingError
from annotation.stitching_border_stops import run_border_stops
from annotation.stitching_deliver import BORDER_STOPS


class Command(BaseCommand):
    help = "Stitching phase 6b: list the measured objects that stop at a tile border (border_stops.csv)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--work", required=True,
            help="Work directory written by the earlier stitching phases (through stitch_measure).",
        )

    def handle(self, *args, **opts):
        try:
            result = run_border_stops(opts["work"])
        except StitchingError as exc:
            raise CommandError(str(exc))

        c = result.counts
        self.stderr.write(f"{c['stops']} stop(s) at tile borders, {c['objects']} object(s), "
                          f"{c['otherwise_core_objects']} of them otherwise core -> {BORDER_STOPS}")
        self.stderr.write(self.style.SUCCESS("ok"))
