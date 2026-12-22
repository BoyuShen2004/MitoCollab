"""stitch_length_review: the page that shows how chosen objects' lengths were measured.

One region holds a ring, a hook, a two-piece object, a branched one, a short rod (centre
curve) and a cylinder cut off at the data edge, split in two tiles along X. Synthetic only.
"""

import csv
import io
import json
import os
import re
import shutil
import subprocess
from unittest import mock, skipUnless

import numpy as np
from django.core.management import CommandError
from django.test import SimpleTestCase
from PIL import Image

from annotation import stitching_length_review as review
from annotation.morphology import mask_topology, measure_morphology, trace_length
from annotation.stitching import StitchingError
from annotation.test_morphology import (
    VOXEL,
    arc,
    capsule_x,
    straight_capsule,
    tube,
    tube_with_arm,
    y_shape,
)
from annotation.test_stitching import StitchRunMixin, decide_all, read_rows
from annotation.test_stitching_const_review import HARNESS

GAP = 4         # voxels of background between objects, and to the region's faces


def ring():
    return tube(arc(250.0, 360.0, "xy"), 75.0)


def hook():
    """A 600 nm shaft that turns back on itself through a half circle."""
    bend = arc(200.0, 180.0, "xy")
    shaft = np.linspace(bend[0] - (0.0, 0.0, 600.0), bend[0], 1500)
    return tube(np.concatenate([shaft, bend]), 75.0)


def two_pieces():
    piece = capsule_x(75.0, 300.0)
    return np.concatenate([piece, piece], axis=2)


SHAPES = {"ring": ring, "hook": hook, "two pieces": two_pieces, "branched": lambda: y_shape(80.0, 500.0),
          "centre curve": lambda: straight_capsule((0, 0, 1), 400.0, 100.0)}


def region():
    """``(labels, names)``: every shape in a row along Y, label = position in ``names`` + 1, and
    a capsule that runs out of the region's +X face (``cut``)."""
    masks = {name: make() for name, make in SHAPES.items()}
    masks["cut"] = capsule_x(75.0, 800.0)[:, :, :90]
    depth, width = (max(m.shape[a] for m in masks.values()) + 2 * GAP for a in (0, 2))
    labels = np.zeros((depth, sum(m.shape[1] + GAP for m in masks.values()) + GAP, width), np.uint16)
    y = GAP
    for label, (name, m) in enumerate(masks.items(), 1):
        x = width - m.shape[2] if name == "cut" else GAP
        labels[GAP:GAP + m.shape[0], y:y + m.shape[1], x:x + m.shape[2]][m] = label
        y += m.shape[1] + GAP
    return labels, list(masks)


class DrawnLineTests(SimpleTestCase):
    def test_drawn_line_is_the_measured_one(self):
        shapes = {**SHAPES, "ring in XZ": lambda: tube(arc(300.0, 360.0, "xz"), 100.0),
                  "side arm at const 300": lambda: tube_with_arm(450.0)}
        seen = set()
        for name, make in shapes.items():
            with self.subTest(name):
                mask, const = make(), 300.0 if "300" in name else 500.0
                m = measure_morphology(mask, VOXEL, teasar_const_nm=const)
                drawn = review.drawn_line(trace_length(mask, VOXEL, teasar_const_nm=const))
                self.assertEqual(drawn.length_nm, m.length_smoothed_nm)
                apart = float(np.linalg.norm(drawn.ends[0] - drawn.ends[1]))
                if m.end_to_end_nm is None:         # a closed ring: the two ends drawn are one place
                    self.assertLess(apart, 1e-6)
                else:
                    self.assertEqual(apart, m.end_to_end_nm)
                self.assertEqual(len(drawn.ends) + len(drawn.other_ends), m.endpoints)
                self.assertTrue(drawn.placed.any())
                if m.length_method != "skeleton":
                    self.assertTrue(drawn.placed.all())
                seen.add((m.length_method, m.branch_points > 0))
        self.assertEqual(seen, {("skeleton", False), ("skeleton", True), ("centre_curve", False),
                                ("wavefront", False)})

    def test_an_end_on_a_data_edge_is_not_marked_as_placed(self):
        mask = capsule_x(75.0, 800.0)[:, :, :90]
        layer = (0, mask.shape[0], 0, mask.shape[1], mask.shape[2] - 1, mask.shape[2])
        drawn = review.drawn_line(trace_length(mask, VOXEL, cut_boxes=[layer]))
        placed_x = drawn.line[drawn.placed][:, :, 2]
        self.assertLess(placed_x.max(), mask.shape[2] * VOXEL[2] / 2)      # only the free end's half

    def test_another_length_is_refused(self):
        drawn = review.drawn_line(trace_length(hook(), VOXEL))
        row = {"object_id": "7", "length_smoothed_um": repr(drawn.length_nm / 1000.0)}
        review.check_length(drawn, row, "x")
        with self.assertRaisesMessage(StitchingError, "object 7: the line to draw is"):
            review.check_length(drawn, {**row, "length_smoothed_um": repr(drawn.length_nm / 1000.0 + 1e-5)}, "x")


class TopologyTests(SimpleTestCase):
    def test_pieces_and_holes(self):
        for name, pieces, holes in (("ring", 1, 1), ("hook", 1, 0), ("two pieces", 2, 0), ("branched", 1, 0)):
            with self.subTest(name):
                shape = mask_topology(SHAPES[name]())
                self.assertEqual((len(shape.piece_voxels), shape.holes, shape.cavities), (pieces, holes, 0))
                self.assertEqual(shape.euler_number, pieces - holes)
        self.assertEqual(sum(mask_topology(two_pieces()).piece_voxels), int(two_pieces().sum()))

    def test_almost_closed_ring_has_no_hole(self):
        self.assertEqual(mask_topology(tube(arc(250.0, 310.0, "xy"), 75.0)).holes, 0)

    def test_cavity_is_not_a_hole(self):
        box = np.ones((7, 7, 7), bool)
        box[3, 3, 3] = False
        self.assertEqual((mask_topology(box).holes, mask_topology(box).cavities), (0, 1))
        box[:, 3, 3] = False        # drilled through: a hole, and one that touches the array's faces
        self.assertEqual((mask_topology(box).holes, mask_topology(box).cavities), (1, 0))

    def test_corner_contact_joins_pieces(self):
        mask = np.zeros((4, 4, 4), bool)
        mask[:2, :2, :2] = mask[2:, 2:, 2:] = True
        self.assertEqual(mask_topology(mask).piece_voxels, [16])


class ObjectIdFileTests(StitchRunMixin, SimpleTestCase):
    def ids(self, text):
        path = self.make_dir() / "ids.txt"
        path.write_text(text)
        return review.read_object_ids(path)

    def test_comments_blank_lines_and_repeats(self):
        self.assertEqual(self.ids("# suspicious\n30\n\n7  # ring\n30\n"), [30, 7])

    def test_bad_files_are_refused(self):
        with self.assertRaisesMessage(StitchingError, "ids.txt:2: '7 8' is not an object_id"):
            self.ids("1\n7 8\n")
        with self.assertRaisesMessage(StitchingError, "lists no object_id"):
            self.ids("# nothing\n")
        with self.assertRaisesMessage(StitchingError, "not found"):
            review.read_object_ids(self.make_dir() / "missing.txt")


class LengthReviewPageTests(StitchRunMixin, SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.labels, cls.shape_names = region()

    def work(self):
        """A measured work directory of the region in two tiles, and ``{shape: object_id}``."""
        import tifffile

        tiles_dir = self.make_dir()
        z, y, x = self.labels.shape
        half = x // 2
        for x0, x1 in ((0, half), (half, x)):
            tifffile.imwrite(str(tiles_dir / f"0-{z}_0-{y}_{x0}-{x1}_s.tif"), self.labels[:, :, x0:x1],
                             photometric="minisblack")
        work = self.stitch(tiles_dir, decide_all("yes"))
        self.measure(work)
        first = f"0-{z}_0-{y}_0-{half}_s"
        ids = {}
        for label, name in enumerate(self.shape_names, 1):
            tile = first if (self.labels[:, :, :half] == label).any() else f"0-{z}_0-{y}_{half}-{x}_s"
            ids[name] = self.object_of(work, tile, label)
        return work, ids

    def page(self, work, ids, *extra):
        listed = self.make_dir() / "ids.txt"
        listed.write_text("# to review\n" + "\n".join(map(str, ids)) + "\n")
        out = self.make_dir() / "review"
        return out, self.call("stitch_length_review", "--work", str(work), "--object-ids", str(listed),
                              "--out", str(out), *extra)

    def snapshot(self, work):
        return {p.relative_to(work): p.read_bytes() for p in work.rglob("*") if p.is_file()}

    def test_page_and_export(self):
        work, ids = self.work()
        before = self.snapshot(work)
        out, err = self.page(work, ids.values())
        self.assertIn(f"{len(ids)} card(s), every drawn line as long as length_smoothed_um: 1 with a through-hole, "
                      "1 in several pieces", err)
        self.assertEqual(self.snapshot(work), before)
        page = (out / "index.html").read_text()
        # Self-contained: no address, and every file it names is in the folder.
        self.assertNotRegex(page, r"https?://")
        for source in re.findall(r'src="([^"]+)"', page):
            with Image.open(out / source) as image:
                self.assertEqual(image.size, (420, 420))
        self.assertEqual(len(re.findall(r'src="crops/', page)), 3 * len(ids))
        self.assertEqual(page.count(review.QUESTION), len(ids))
        self.assertNotRegex(page, r"__[A-Z_]+__")
        for value, label, _, _ in review.DECISIONS:
            self.assertRegex(page, f'data-decision="{value}">{label} ')
        rows = {r["object_id"]: r for r in read_rows(work / "measurements.csv")}
        listed = {r["object_id"]: r for r in csv.DictReader(io.StringIO((out / "objects.csv").read_text()))}
        self.assertEqual(tuple(next(iter(listed.values()))), review.OBJECTS_FIELDS)
        self.assertEqual(list(listed), [str(i) for i in ids.values()])       # in the file's order
        for name, object_id in ids.items():
            with self.subTest(name):
                row = listed[str(object_id)]
                self.assertEqual({f: row[f] for f in review.MEASURED_FIELDS},
                                 {f: rows[str(object_id)][f] for f in review.MEASURED_FIELDS})
                self.assertEqual((row["pieces"], row["through_holes"]),
                                 ("2" if name == "two pieces" else "1", "1" if name == "ring" else "0"))
        self.assertIn("yes, 1 (Euler number 0)", page)
        # The line, its end-cap casing, the raw skeleton and the ends are all drawn.
        with Image.open(out / f"crops/object{ids['hook']}_xy.png") as image:
            pixels = np.asarray(image.convert("RGB")).reshape(-1, 3)
        for color in (review.COLOR_LINE, review.COLOR_CAP, review.COLOR_RAW, review.COLOR_END):
            self.assertTrue((pixels == color).all(axis=1).any(), color)

    def test_edge_touching_object_uses_the_run_s_cut_layers(self):
        work, ids = self.work()
        row = self.measurements(work)[ids["cut"]]
        self.assertEqual(row["touches_edge"], "true")
        out, _ = self.page(work, [ids["cut"]])
        self.assertIn(f"{row['edge_faces']}; an end there is not carried to a tip", (out / "index.html").read_text())
        # Without the layers the line is another one, and the command stops rather than show it.
        with mock.patch.object(review, "edge_layers", return_value=[]):
            with self.assertRaisesMessage(CommandError, f"object {ids['cut']}: the line to draw is"):
                self.page(work, [ids["cut"]])

    def test_unknown_and_unmeasured_objects_are_refused(self):
        work, ids = self.work()
        with self.assertRaisesMessage(CommandError, "not in measurements.csv: object_id 999999"):
            self.page(work, [ids["ring"], 999999])
        self.measure(work, "--max-crop-voxels", "1000")
        with self.assertRaisesMessage(CommandError, f"object {ids['ring']} has no measured length to draw (crop_limit)"):
            self.page(work, [ids["ring"]])

    def test_changed_tile_is_refused(self):
        work, ids = self.work()
        path = read_rows(work / "tiles.csv")[0]["path"]
        os.utime(path, ns=(1, 1))
        with self.assertRaisesMessage(CommandError, "changed since stitch_ids; rerun stitch_ids"):
            self.page(work, [ids["ring"]])

    def test_a_length_from_another_run_stops_the_command(self):
        work, ids = self.work()
        rows = read_rows(work / "measurements.csv")
        for row in rows:
            row["length_smoothed_um"] = repr(float(row["length_smoothed_um"]) * 1.001)
        with open(work / "measurements.csv", "w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        with self.assertRaisesMessage(CommandError, "The page would not show what was measured, so it was not written"):
            self.page(work, [ids["hook"]])

    def test_output_folder(self):
        work, ids = self.work()
        before = self.snapshot(work)
        listed = self.make_dir() / "ids.txt"
        listed.write_text(f"{ids['hook']}\n")
        args = ("stitch_length_review", "--work", str(work), "--object-ids", str(listed))
        # The default folder is inside the work directory, and is all that changes there.
        self.call(*args)
        with self.assertRaisesMessage(CommandError, "is not empty; pass --overwrite"):
            self.call(*args)
        self.call(*args, "--overwrite")
        after = self.snapshot(work)
        self.assertEqual({p: b for p, b in after.items() if p.parts[0] != "length_review"}, before)
        # --overwrite must never be able to replace the work directory's own objects.csv.
        with self.assertRaisesMessage(CommandError, "--out is the work directory itself"):
            self.call(*args, "--out", str(work), "--overwrite")
        self.assertEqual(self.snapshot(work), after)

    @skipUnless(shutil.which("node"), "node is not installed")
    def test_page_script_decides_and_exports(self):
        work, ids = self.work()
        out, _ = self.page(work, [ids["ring"]])
        page = (out / "index.html").read_text()
        script = re.search(r"<script>\n(.*?)</script>", page, re.S).group(1)
        data = re.search(r'id="review-data">(.*?)</script>', page, re.S).group(1)
        harness = (HARNESS.replace("__IDS__", '["c0000"]').replace("__DATA__", json.dumps(data))
                   .replace('["yes", "no", "unsure"]', json.dumps([d[0] for d in review.DECISIONS]))
                   .replace('key: "y"', 'key: "2"').replace("arm on the left", "twice round"))
        path = out / "harness.js"
        path.write_text(harness.replace("__SCRIPT__", script))
        run = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result["progress"], ["0 / 1 decided", "1 / 1 decided"])
        (exported,) = csv.DictReader(io.StringIO(result["exported"]))
        self.assertEqual(tuple(exported), review.EXPORT_FIELDS)
        self.assertEqual((exported["object_id"], exported["decision"], exported["note"], exported["reviewer"]),
                         (str(ids["ring"]), "too_long", "twice round", "vv"))
        self.assertEqual(exported["length_smoothed_um"], self.measurements(work)[ids["ring"]]["length_smoothed_um"])
        self.assertEqual(exported["through_holes"], "1")
