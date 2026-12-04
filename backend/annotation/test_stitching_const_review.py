"""stitch_measure --compare-teasar-const and the stitch_const_review page.

A tube with a 450 nm side arm (radius 80 nm) is split across an X seam: TEASAR const 500
does not skeletonise the arm, 300 does. Synthetic tiles only.
"""

import csv
import io
import json
import re
import shutil
import subprocess
from unittest import skipUnless

import numpy as np
from django.core.management import CommandError
from django.test import SimpleTestCase
from PIL import Image

from annotation import stitching_const_review
from annotation.morphology import MORPHOLOGY_FIELDS
from annotation.stitching import StitchingError
from annotation.test_morphology import tube_with_arm, write_mask_tiles
from annotation.test_stitching import StitchRunMixin, decide_all, read_rows

MARGIN = 3


def arm_region():
    """The arm object inside a region with ``MARGIN`` voxels of background all round, and the
    names of two tiles that split the region at the middle of X."""
    arm = tube_with_arm(450.0)
    region = np.zeros(tuple(n + 2 * MARGIN for n in arm.shape), bool)
    region[MARGIN:-MARGIN, MARGIN:-MARGIN, MARGIN:-MARGIN] = arm
    z, y, x = region.shape
    half = x // 2
    return region, (f"0-{z}_0-{y}_0-{half}_s", f"0-{z}_0-{y}_{half}-{x}_s")


class CompareRunTests(StitchRunMixin, SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.region, cls.names = arm_region()

    def work(self):
        tiles_dir = self.make_dir()
        write_mask_tiles(tiles_dir, self.names, self.region)
        return self.stitch(tiles_dir, decide_all("yes"))

    def test_second_file_has_the_same_rows_at_the_other_const(self):
        work = self.work()
        self.measure(work)
        alone = (work / "measurements.csv").read_text()
        err = self.measure(work, "--compare-teasar-const", "300")
        self.assertIn("also skeletonising every object at TEASAR const 300 nm for comparison", err)
        self.assertIn("TEASAR const 300 nm -> measurements_teasar300.csv: 1 object(s) with other branch points", err)
        # measurements.csv is exactly what a run without the option writes.
        self.assertEqual((work / "measurements.csv").read_text(), alone)
        (row,) = read_rows(work / "measurements.csv")
        (other,) = read_rows(work / "measurements_teasar300.csv")
        self.assertEqual(list(other), list(row))
        changed = {"skeleton_length_um", *MORPHOLOGY_FIELDS}
        self.assertEqual({f: row[f] for f in row if f not in changed}, {f: other[f] for f in other if f not in changed})
        self.assertEqual((row["member_count"], row["touches_edge"]), ("2", "false"))
        self.assertEqual((row["branch_points"], row["endpoints"]), ("0", "2"))
        self.assertEqual((other["branch_points"], other["endpoints"]), ("1", "3"))
        self.assertGreater(float(other["skeleton_length_um"]), float(row["skeleton_length_um"]))
        run = json.loads((work / "measure_run.json").read_text())
        self.assertEqual((run["teasar_const_nm"], run["compare_teasar_const_nm"], run["compare_file"]),
                         (500.0, 300.0, "measurements_teasar300.csv"))
        self.assertIn("--compare-teasar-const 300", run["command"])

    def test_bad_comparison_values_are_refused(self):
        work = self.work()
        with self.assertRaisesMessage(CommandError, "--compare-teasar-const 500 is the const of the run itself"):
            self.measure(work, "--compare-teasar-const", "500")
        with self.assertRaisesMessage(CommandError, "TEASAR const must be a positive number of nm"):
            self.measure(work, "--compare-teasar-const", "-1")

    def page(self, work, *extra):
        out = self.make_dir() / "review"
        err = self.call("stitch_const_review", "--work", str(work), "--out", str(out), *extra)
        return out, err

    def test_review_page(self):
        work = self.work()
        self.measure(work)
        with self.assertRaisesMessage(CommandError, "rerun stitch_measure with --compare-teasar-const"):
            self.page(work)
        self.measure(work, "--compare-teasar-const", "300")
        before = {p.name: p.read_bytes() for p in work.iterdir() if p.is_file()}
        out, err = self.page(work)
        self.assertIn("1 object(s): 1 with other branch points or skeleton ends, 0 of them not core", err)
        self.assertIn("1 card(s)", err)
        # Nothing in the work directory is touched.
        self.assertEqual({p.name: p.read_bytes() for p in work.iterdir() if p.is_file()}, before)
        page = (out / "index.html").read_text()
        data = json.loads(re.search(r'id="review-data">(.*?)</script>', page, re.S).group(1))
        (card,) = data["cards"]
        (row,) = read_rows(work / "measurements.csv")
        self.assertEqual((card["object_id"], card["branch_points"], card["compare_branch_points"]),
                         (row["object_id"], "0", "1"))
        self.assertEqual((card["teasar_const_nm"], card["compare_teasar_const_nm"]), ("500", "300"))
        self.assertEqual(data["fields"], list(stitching_const_review.EXPORT_FIELDS))
        self.assertIn("Does the orange arm stick out from the body?", page)
        for view in ("xy", "xz", "yz"):
            image = out / "crops" / f"object{row['object_id']}_{view}.png"
            self.assertIn(f'src="crops/{image.name}"', page)
            with Image.open(image) as im:
                self.assertEqual(im.size, (stitching_const_review.PANEL, stitching_const_review.PANEL))
                pixels = np.asarray(im.convert("RGB")).reshape(-1, 3)
            # The arm is drawn in orange (only at 300) on at least the view across it.
            if view in ("xy", "yz"):
                self.assertTrue((pixels == stitching_const_review.COLOR_NEW).all(axis=1).any(), view)
        (listed,) = list(csv.DictReader(io.StringIO((out / "objects.csv").read_text())))
        self.assertEqual(tuple(listed), stitching_const_review.OBJECTS_FIELDS)
        self.assertEqual(listed["object_id"], row["object_id"])
        # A second page into the same folder needs --overwrite.
        with self.assertRaisesMessage(CommandError, "is not empty; pass --overwrite"):
            self.call("stitch_const_review", "--work", str(work), "--out", str(out))
        self.call("stitch_const_review", "--work", str(work), "--out", str(out), "--overwrite")

    @skipUnless(shutil.which("node"), "node is not installed")
    def test_page_script_decides_and_exports(self):
        work = self.work()
        self.measure(work, "--compare-teasar-const", "300")
        out, _ = self.page(work)
        page = (out / "index.html").read_text()
        script = re.search(r"<script>\n(.*?)</script>", page, re.S).group(1)
        data = re.search(r'id="review-data">(.*?)</script>', page, re.S).group(1)
        ids = re.findall(r'<section class="card" id="(c\d+)"', page)
        harness = HARNESS.replace("__IDS__", json.dumps(ids)).replace("__DATA__", json.dumps(data))
        path = out / "harness.js"
        path.write_text(harness.replace("__SCRIPT__", script))
        self.assertEqual(subprocess.run(["node", "--check", str(path)], capture_output=True, text=True).returncode, 0)
        run = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result["progress"], ["0 / 1 decided", "1 / 1 decided"])
        (exported,) = list(csv.DictReader(io.StringIO(result["exported"])))
        (row,) = read_rows(work / "measurements.csv")
        self.assertEqual((exported["object_id"], exported["decision"], exported["note"], exported["reviewer"]),
                         (row["object_id"], "yes", "arm on the left", "vv"))
        self.assertEqual(exported["compare_branch_points"], "1")


HARNESS = r"""
const els = {}; const docL = {}; let blob = null;
function mk(id) { return els[id] || (els[id] = { id, hidden: false, value: "", checked: false, textContent: "", L: {}, attrs: {},
  classList: { s: new Set(), toggle(c, on) { on ? this.s.add(c) : this.s.delete(c); } },
  addEventListener(t, f) { this.L[t] = f; }, fire(t) { this.L[t].call(this, { target: this }); },
  getAttribute(a) { return this.attrs[a]; }, blur() {}, click() {}, remove() {} }); }
const IDS = __IDS__;
const buttons = ["yes", "no", "unsure"].map(d => { const b = mk("btn-" + d); b.attrs["data-decision"] = d; return b; });
const noteEls = IDS.map(id => { const n = mk("note-" + id); n.attrs["data-note"] = id; return n; });
global.document = { getElementById: id => id === "review-data" ? { textContent: __DATA__ } : mk(id),
  querySelectorAll: q => q.includes("data-note") ? noteEls : buttons, addEventListener(t, f) { docL[t] = f; },
  createElement: () => mk("a"), body: { appendChild() {} } };
global.localStorage = { store: {}, getItem(k) { return k in this.store ? this.store[k] : null; },
  setItem(k, v) { this.store[k] = String(v); } };
global.Blob = class { constructor(p) { this.text = p.join(""); } };
global.URL = { createObjectURL: b => { blob = b; return "blob:x"; }, revokeObjectURL() {} };
global.FileReader = class { readAsText(f) { this.result = f.text; this.onload(); } };
__SCRIPT__
const progress = [els.progress.textContent];
els.reviewer.value = "vv"; els.reviewer.fire("input");
noteEls[0].value = "arm on the left"; noteEls[0].fire("input");
docL.keydown({ key: "y", target: { tagName: "BODY" }, preventDefault() {} });
progress.push(els.progress.textContent);
els.export.fire("click");
console.log(JSON.stringify({ progress, exported: blob.text }));
"""


class DifferingCoreTests(SimpleTestCase):
    def row(self, object_id, branch_points, endpoints, **extra):
        return {"object_id": str(object_id), "branch_points": str(branch_points), "endpoints": str(endpoints),
                "touches_edge": "false", "unproofread_tiles": "0", "unresolved_contacts": "0",
                "skipped_reason": "", **extra}

    def test_only_core_objects_that_differ(self):
        rows = [self.row(1, 0, 2), self.row(2, 0, 2), self.row(3, 0, 2, touches_edge="true"),
                self.row(4, 0, 2, unproofread_tiles="1"), self.row(5, 0, 2, crosses_region_boundary="true"),
                self.row(6, 0, 2, unresolved_contacts="2"), self.row(7, "", "", skipped_reason="crop_limit"),
                self.row(8, 1, 3), self.row(9, 2, 4)]
        other = [self.row(1, 1, 3), self.row(2, 0, 2), self.row(3, 1, 3, touches_edge="true"),
                 self.row(4, 1, 3, unproofread_tiles="1"), self.row(5, 1, 3, crosses_region_boundary="true"),
                 self.row(6, 1, 3, unresolved_contacts="2"), self.row(7, "", "", skipped_reason="crop_limit"),
                 self.row(8, 1, 4), self.row(9, 1, 3)]
        pairs, counts = stitching_const_review.differing_core(rows, other)
        # 1: a branch more; 8: an end more, same branch points; 9: a branch fewer.
        self.assertEqual([a["object_id"] for a, _ in pairs], ["1", "8", "9"])
        self.assertEqual(counts, {"objects": 9, "differ": 7, "differ_not_core": 4, "skipped": 1, "cards": 3})

    def test_files_of_different_runs_are_refused(self):
        with self.assertRaises(StitchingError):
            stitching_const_review.differing_core([self.row(1, 0, 2)], [self.row(2, 0, 2)])
