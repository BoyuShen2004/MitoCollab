"""Round numbers must keep counting after a manager has decided a round.

Reproduces the bug where a resubmission after "request revision" or "reject"
was labelled round 1 again, because the new row only linked to a *pending*
previous submission.
"""
from django.test import TestCase

from annotation.services import reject_submission, request_revision
from annotation.test_review_loop import HISTORY_ON, ReviewFixtureMixin


@HISTORY_ON
class RoundNumberAfterReviewTests(ReviewFixtureMixin, TestCase):
    def setUp(self):
        self.build()

    def test_resubmission_after_revision_is_round_two(self):
        first = self.submit("a.tif")
        request_revision(first, reviewer=self.manager, comments="fix one")
        second = self.submit("b.tif")
        second.refresh_from_db()
        self.assertEqual(first.round_number, 1)
        self.assertEqual(second.round_number, 2)

    def test_resubmission_after_reject_is_round_two(self):
        first = self.submit("a.tif")
        reject_submission(first, reviewer=self.manager, comments="no")
        second = self.submit("b.tif")
        second.refresh_from_db()
        self.assertEqual(second.round_number, 2)
