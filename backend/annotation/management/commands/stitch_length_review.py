"""Review page that shows how the length of chosen stitched objects was measured.

Draws the raw skeleton and the line ``length_smoothed_um`` is measured on over three
projections of each listed object, and asks whether the line runs once along the whole
mitochondrion. Stops if a drawn line is not as long as measurements.csv says. Reads the
tiles; changes nothing in the work directory outside the page's own folder. See
docs/engineering/stitching.md.

    python manage.py stitch_length_review --work stitch_p10 --object-ids suspicious.txt --out /scratch/length_review
"""

from django.core.management.base import BaseCommand, CommandError

from annotation.stitching import StitchingError
from annotation.stitching_length_review import build_length_review


class Command(BaseCommand):
    help = "Write a review page that shows the measured line of chosen stitched objects."

    def add_arguments(self, parser):
        parser.add_argument("--work", required=True, help="Work directory of a stitch_measure run.")
        parser.add_argument("--object-ids", required=True, metavar="FILE",
                            help="Text file with one object_id per line; # starts a comment.")
        parser.add_argument("--out", default=None, help="Output folder (default: <work>/length_review).")
        parser.add_argument("--overwrite", action="store_true",
                            help="Replace index.html and crops/ in a non-empty output folder.")

    def handle(self, *args, **opts):
        def log(message):
            self.stderr.write(message)
            self.stderr.flush()

        try:
            result = build_length_review(opts["work"], opts["object_ids"], opts["out"], overwrite=opts["overwrite"],
                                         log=log)
        except StitchingError as exc:
            raise CommandError(str(exc))
        cards = result.cards
        self.stderr.write(
            f"{len(cards)} card(s), every drawn line as long as length_smoothed_um: "
            f"{sum(c['through_holes'] > 0 for c in cards)} with a through-hole, "
            f"{sum(c['pieces'] > 1 for c in cards)} in several pieces -> {result.out / 'index.html'}"
        )
        self.stderr.write(self.style.SUCCESS("ok"))
