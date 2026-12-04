"""Review page for two TEASAR const settings on the same stitched objects.

Reads measurements.csv and the file ``stitch_measure --compare-teasar-const`` wrote beside
it, takes the core objects whose skeleton has other branch points or ends in the two, and
writes a self-contained page (index.html, crops/, objects.csv) that draws both skeletons on
each object and asks whether what the second setting adds sticks out from the body. Reads
the tiles; changes nothing in the work directory. See docs/engineering/stitching.md.

    python manage.py stitch_measure --work stitch_p10 --voxel-size-zyx 30 8 8 --compare-teasar-const 300
    python manage.py stitch_const_review --work stitch_p10 --out /scratch/const_review
"""

from django.core.management.base import BaseCommand, CommandError

from annotation.stitching import StitchingError
from annotation.stitching_const_review import build_const_review


class Command(BaseCommand):
    help = "Write a review page for the core objects whose skeleton differs between two TEASAR const settings."

    def add_arguments(self, parser):
        parser.add_argument("--work", required=True,
                            help="Work directory of a stitch_measure --compare-teasar-const run.")
        parser.add_argument("--out", default=None, help="Output folder (default: <work>/const_review).")
        parser.add_argument("--overwrite", action="store_true",
                            help="Replace index.html and crops/ in a non-empty output folder.")

    def handle(self, *args, **opts):
        def log(message):
            self.stderr.write(message)
            self.stderr.flush()

        try:
            result = build_const_review(opts["work"], opts["out"], overwrite=opts["overwrite"], log=log)
        except StitchingError as exc:
            raise CommandError(str(exc))
        c = result.counts
        self.stderr.write(
            f"{c['objects']} object(s): {c['differ']} with other branch points or skeleton ends, "
            f"{c['differ_not_core']} of them not core, {c['skipped']} skipped (crop_limit); "
            f"{c['cards']} card(s) -> {result.out / 'index.html'}"
        )
        self.stderr.write(self.style.SUCCESS("ok"))
