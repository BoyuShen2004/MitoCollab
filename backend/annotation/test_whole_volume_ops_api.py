"""API-level no-autosave tests for whole-volume label plans.

``test_cellable_port.py`` already covers the split/merge *algorithms* on plain
arrays. These tests cover the part a unit test cannot: that going through the
HTTP endpoint returns an applicable before/after plan while leaving the
working volume and labels summary untouched until explicit Save.

That distinction matters because a successful plan that changes an mtime has
already bypassed pending Undo and violated the explicit-Save contract.

Every test runs against an isolated temporary ``MITO_DATA_ROOT`` and a source
image in its own tempdir, so nothing here can touch real microscopy data.
"""

from __future__ import annotations

import tempfile
import threading
from unittest import mock
from pathlib import Path

import numpy as np
import tifffile
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from annotation.models import AnnotationTask
from core.choices import TaskType
from projects.models import Dataset, Project
from volumes.models import Volume

User = get_user_model()

# Big enough that each blob below clears ``split_components.SIZE_THRESHOLD``
# (100 voxels). Split deliberately deletes components smaller than that as
# noise, so an undersized fixture would test the discard path while looking
# like a broken split.
SHAPE = (6, 20, 20)
BLOB_VOXELS = 4 * 6 * 6  # 144, comfortably over the threshold


class WholeVolumeOpsApiTestCase(TestCase):
    """One task whose working copy holds two separate 3-D blobs."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "data"
        self.root.mkdir(parents=True)

        # Source image lives outside the data root and is read-only input.
        self.external = Path(self.tmp.name) / "source"
        self.external.mkdir(parents=True)
        self.image = self.external / "cortex.tif"
        tifffile.imwrite(str(self.image), np.full(SHAPE, 180, dtype=np.uint8))

        self.user = User.objects.create_user(username="editor", password="x")
        self.project = Project.objects.create(title="Proj", created_by=self.user)
        self.dataset = Dataset.objects.create(project=self.project, name="DS")
        self.volume = Volume.objects.create(
            project=self.project,
            dataset=self.dataset,
            name="cortex",
            image_path=str(self.image),
        )
        self.task = AnnotationTask.objects.create(
            project=self.project,
            volume=self.volume,
            assigned_to=self.user,
            z_start=0,
            z_end=SHAPE[0],
            y_end=SHAPE[1],
            x_end=SHAPE[2],
            task_type=TaskType.MANUAL_ANNOTATION,
        )
        self.client.force_login(self.user)

    # --- helpers ---------------------------------------------------------

    def _working_path(self) -> Path:
        from annotation.label_paths import working_label_rel_path
        from annotation.visualization.slice_io import resolve_path

        return resolve_path(working_label_rel_path(self.volume))

    def _seed_working_copy(self, mask: np.ndarray) -> Path:
        """Write `mask` as the volume's working copy, through the real path."""
        from annotation.services import _save_label_volume
        from annotation.visualization import slice_io

        slice_io.clear_caches()
        _save_label_volume(self.volume, mask)
        return self._working_path()

    def _read_working(self) -> np.ndarray:
        from annotation.visualization.slice_io import read_label_array

        return np.asarray(read_label_array(self._working_path()))

    def _summary_labels(self) -> set[int]:
        """Label ids the labels-summary endpoint reports."""
        resp = self.client.get(f"/api/tasks/{self.task.pk}/labels-summary/")
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        data = resp.json()
        rows = data.get("labels", data if isinstance(data, list) else [])
        out = set()
        for row in rows:
            for key in ("label", "label_id", "id"):
                if key in row:
                    out.add(int(row[key]))
                    break
        return out

    def _verified_pending_erase(self, label_id: int = 7) -> list[dict]:
        """Seed a verified disk label and return a pending plane erasing it."""
        from annotation.services import (
            _load_label_metadata_store,
            _save_label_metadata_store,
        )
        from annotation.visualization.slice_io import encode_label_rle

        store, path = _load_label_metadata_store(self.volume)
        store.verify(label_id)
        _save_label_metadata_store(store, path)
        pending = self._read_working()[-1].copy()
        pending[pending == label_id] = 0
        return [{
            "index": SHAPE[0] - 1,
            "shape": list(pending.shape),
            "runs": encode_label_rle(pending),
        }]

    @staticmethod
    def _apply_z_plan(before: np.ndarray, payload: dict) -> np.ndarray:
        from annotation.visualization.slice_io import decode_label_rle

        applied = before.copy()
        for item in payload.get("slices", []):
            applied[int(item["index"])] = decode_label_rle(
                item["runs"], tuple(item["shape"])
            )
        return applied

    @staticmethod
    def _two_blobs() -> np.ndarray:
        """Two spatially disconnected blobs, both labelled 5, plus a label 9.

        Each blob is `BLOB_VOXELS` voxels so Split keeps both instead of
        discarding them as sub-threshold noise, and they are separated on both
        y and x so they are genuinely disconnected in 3-D.
        """
        mask = np.zeros(SHAPE, dtype=np.int32)
        mask[0:4, 2:8, 2:8] = 5
        mask[0:4, 12:18, 12:18] = 5
        mask[0:4, 2:8, 12:18] = 9
        return mask


class BinarySplitPreview(WholeVolumeOpsApiTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(override_settings(MITO_DATA_ROOT=self.root))

    def split(self, mode, **kwargs):
        return self.client.post(f"/api/tasks/{self.task.pk}/split-components/",
                                {"label": 5, "mode": mode, **kwargs}, content_type="application/json")

    def test_stream_flushes_a_complete_candidate_before_requesting_the_next(self):
        import json
        import zlib
        mask = np.zeros(SHAPE, dtype=np.int32)
        mask[:, 2:17, 2:18] = 5
        self._seed_working_copy(mask)
        expected = self.split("preview_two").json()["candidates"]
        self.assertGreater(len(expected), 1)
        response = self.client.post(f"/api/tasks/{self.task.pk}/split-components/",
                                    {"label": 5, "mode": "preview_two", "stream": True},
                                    content_type="application/json", HTTP_ACCEPT_ENCODING="gzip")
        self.assertTrue(response.streaming)
        self.assertEqual(response["Content-Encoding"], "gzip")
        decoder = zlib.decompressobj(wbits=31)
        chunks = iter(response.streaming_content)
        first = json.loads(decoder.decompress(next(chunks)))
        self.assertEqual(first["candidate"], expected[0])
        rest = b"".join(decoder.decompress(chunk) for chunk in chunks)
        records = [json.loads(line) for line in rest.splitlines()]
        self.assertEqual([r["candidate"] for r in records[:-1]], expected[1:])
        self.assertEqual(records[-1], {"done": True})
        np.testing.assert_array_equal(self._read_working(), mask)

    def test_indexed_and_cold_bounds_match_draft_overlays_on_every_axis(self):
        from annotation import services
        from annotation.cellable_port import labels_3d
        from annotation.visualization.slice_io import encode_label_rle

        mask = self._two_blobs()
        mask[0, 0, 0] = 88
        path = self._seed_working_copy(mask)
        for dim, axis in enumerate(("z", "y", "x")):
            plane = np.take(mask, 0, axis=dim).copy()
            plane[plane == 5] = 0
            plane[0, 0] = 5
            pending = [{"index": 0, "shape": list(plane.shape), "runs": encode_label_rle(plane)}]
            reader = services._LazyPlanLabels(self.task, axis, pending)
            bbox, maximum, _ = services._scan_label_bbox(reader, 5)
            expected = mask.copy()
            np.moveaxis(expected, dim, 0)[0] = plane
            crop = tuple(slice(a, b) for a, b in zip(bbox[::2], bbox[1::2]))
            np.testing.assert_array_equal(services._load_label_crop(reader, bbox), expected[crop])
            for warm in (False, True):
                labels_3d.forget_summary(path)
                if warm:
                    labels_3d.label_summary(path)
                self.assertEqual(services._binary_label_extent(reader, 5), (bbox, maximum))
            reader.close()

    def test_slicewise_depth_matches_reference_with_anisotropy_and_border_hits(self):
        from scipy import ndimage as ndi
        from annotation.cellable_port.binary_split import _interior_depth

        rng = np.random.default_rng(123)
        for shape in [(9, 7, 13), (1, 4, 3), (5, 1, 1)]:
            mask = rng.random(shape) > 0.1
            spacing = np.array([4.0, 1.15, 1.0], dtype=np.float32)
            expected = ndi.distance_transform_edt(np.pad(mask, 1), sampling=spacing)
            np.testing.assert_array_equal(_interior_depth(mask, spacing),
                                          expected[1:-1, 1:-1, 1:-1].astype(np.float32))

    def test_binary_limit_uses_box_including_background_and_accepts_exact_limit(self):
        import math

        mask = self._two_blobs()
        self._seed_working_copy(mask)
        dims = tuple(int(coords.max() - coords.min() + 1) for coords in np.where(mask == 5))
        voxels = math.prod(dims)
        for variable in ("MITO_BINARY_PREVIEW_MAX_VOXELS", "MITO_TOOL_PLAN_MAX_VOXELS"):
            limits = dict(MITO_BINARY_PREVIEW_MAX_VOXELS=str(voxels), MITO_TOOL_PLAN_MAX_VOXELS=str(voxels))
            limits[variable] = str(voxels - 1)
            with mock.patch.dict("os.environ", limits):
                response = self.split("preview_two")
                self.assertEqual(response.status_code, 400)
                self.assertIn(f"{voxels:,} bounding-box voxels", response.json()["detail"])
        with mock.patch.dict("os.environ", {"MITO_BINARY_PREVIEW_MAX_VOXELS": str(voxels)}):
            self.assertEqual(self.split("preview_two").status_code, 200)

    def test_automatic_neck_separates_a_side_lobe_from_an_elongated_body(self):
        from annotation.cellable_port.binary_split import binary_candidates

        z, y, x = np.ogrid[:25, :45, :90]
        body = (z-12)**2 + (y-14)**2 + (x-np.clip(x, 20, 75))**2 <= 7**2
        body |= (z-12)**2 + (y-14)**2 + (x-23)**2 <= 8**2
        side = (z-12)**2 + (y-32)**2 + (x-np.clip(x, 19, 35))**2 <= 5**2
        mask = body | side
        mask[12, 20:29, 26] = True
        candidates = list(binary_candidates(mask, np.zeros(mask.shape, dtype=np.uint8), (1,1,1), []))
        name, child = candidates[0]
        self.assertEqual(name, "Narrow neck")
        self.assertEqual(child[12,14,23], child[12,14,75])
        self.assertNotEqual(child[12,14,23], child[12,32,26])
        np.testing.assert_array_equal(child[body], np.full(body.sum(), child[12,14,23]))
        np.testing.assert_array_equal(child[side], np.full(side.sum(), child[12,32,26]))

    def test_native_preview_preserves_single_voxels_color_and_axis_order(self):
        import base64
        mask = np.zeros(SHAPE, dtype=np.int32)
        mask[1:4, 3:7, 2:8] = 5
        mask[2, 8, 12] = 5
        self._seed_working_copy(mask)
        seeds = [{"z": 1, "y": 3, "x": 2}, {"z": 2, "y": 8, "x": 12}]
        preview, = self.split("preview_two", surface_format="voxels_v1", seeds=seeds).json()["candidates"]
        self.assertNotIn("meshes", preview)
        grid = preview["voxels"]
        expected = mask[1:4, 3:9, 2:13].copy()
        expected[expected == 5] = 1
        expected[1, 5, 10] = 2
        data = np.frombuffer(base64.b64decode(grid["data"]), dtype=np.uint8)
        indices = np.arange(expected.size)
        labels = (data[indices // 4] >> ((indices % 4) * 2)) & 3
        np.testing.assert_array_equal(labels.reshape(grid["shape"]), expected)

    def test_automatic_split_skips_speck_but_can_split_the_main_body(self):
        mask = self._two_blobs()
        mask[2, 6, 6:15] = 5
        mask[2, 6:15, 14] = 5
        mask[0, 0, 0] = 5
        self._seed_working_copy(mask)
        candidates = self.split("preview_two").json()["candidates"]
        self.assertTrue(candidates)
        for candidate in candidates:
            self.assertGreaterEqual(min(candidate["counts"]), 32)
            self.assertEqual(sum(candidate["counts"]), np.count_nonzero(mask == 5))
            plan = self.split("apply_two", choice=candidate["key"]).json()
            after = self._apply_z_plan(mask, plan)
            self.assertEqual(after[0, 0, 0], 5)
            self.assertEqual(np.count_nonzero(after == plan["new_label_ids"][0]), candidate["counts"][1])
        np.testing.assert_array_equal(self._read_working(), mask)

    def test_tiny_label_offers_seeded_override_instead_of_an_automatic_split(self):
        mask = np.zeros(SHAPE, dtype=np.int32)
        mask[1, 1, 1:12] = 5
        self._seed_working_copy(mask)
        response = self.split("preview_two")
        original, = response.json()["candidates"]
        self.assertEqual(original["counts"], [11, 0])
        self.assertEqual(self.split("apply_two", choice=original["key"]).status_code, 400)
        plane = {"frame": original["frame"], "normal": [1, 0, 0], "offset": 0.5}
        manual, = self.split("preview_two", plane=plane).json()["candidates"]
        self.assertEqual(manual["counts"], [10, 1])
        self.assertEqual(self.split("apply_two", plane=plane, choice=manual["key"]).status_code, 200)
        seeds = [{"z": 1, "y": 1, "x": x} for x in (1, 10)]
        candidates = self.split("preview_two", seeds=seeds).json()["candidates"]
        self.assertTrue(candidates)
        self.assertEqual(sum(candidates[0]["counts"]), 11)

    def test_large_parent_rejects_attached_splinter_even_above_32_voxels(self):
        from annotation.cellable_port.binary_split import binary_candidates

        z, y, x = np.ogrid[:41, :41, :65]
        mask = (z-20)**2 + (y-20)**2 + (x-20)**2 <= 18**2
        mask |= (z-20)**2 + (y-20)**2 + (x-53)**2 <= 3**2
        mask[20, 20, 37:54] = True
        image = np.zeros(mask.shape, dtype=np.uint8)
        self.assertEqual(list(binary_candidates(mask, image, (1,1,1), [])), [])
        guided = list(binary_candidates(mask, image, (1,1,1), [(20,20,20), (20,20,53)]))
        self.assertTrue(any(32 < min(child.sum(), mask.sum() - child.sum()) < mask.sum() / 100
                            for _, child in guided))

    def test_fragment_removal_and_transfer_preserve_the_body_and_neighbor(self):
        mask = np.zeros(SHAPE, dtype=np.int32)
        mask[:, 2:10, 2:10] = 5
        mask[2, 5, 10:14] = 5  # attached spur and two disconnected islands
        mask[3, 12, 15:17] = 5
        mask[4, 8, 16] = 5
        mask[1, 6, 12:17] = 17
        self._seed_working_copy(mask)
        original, = self.split("preview_fragment").json()["candidates"]
        self.assertEqual(len(original["meshes"]), 1)
        region = {"frame": original["frame"], "projection": np.diag([.05,.05,.05,1]).flatten().tolist(),
                  "polygon": [[.375,-1],[1,-1],[1,1],[.375,1]]}
        candidate, = self.split("preview_fragment", region=region).json()["candidates"]
        self.assertEqual(candidate["counts"][1], 7)
        self.assertEqual(len(candidate["meshes"]), 2)
        for dest in (0, 17):
            plan = self.split("apply_fragment", region=region, choice=candidate["key"], destination=dest).json()
            self.assertEqual(plan["new_label_ids"], [])
            expected = mask.copy()
            expected[(mask == 5) & (np.indices(SHAPE)[2] >= 10)] = dest
            np.testing.assert_array_equal(self._apply_z_plan(mask, plan), expected)
        # In Split 2-way the outlined voxels get a fresh ID, even if they form
        # several islands or cover the larger side of the original label.
        for left, right, inside in ((.375, 1, np.indices(SHAPE)[2] >= 10),
                                    (-1, .375, np.indices(SHAPE)[2] < 10)):
            outline = dict(region, polygon=[[left,-1],[right,-1],[right,1],[left,1]])
            preview, = self.split("preview_two", region=outline).json()["candidates"]
            plan = self.split("apply_two", region=outline, choice=preview["key"]).json()
            fresh, = plan["new_label_ids"]
            self.assertGreater(fresh, 17)
            expected = mask.copy()
            expected[(mask == 5) & inside] = fresh
            np.testing.assert_array_equal(self._apply_z_plan(mask, plan), expected)
        for dest in (5, 99, -1, None):
            self.assertEqual(self.split("apply_fragment", region=region, choice=candidate["key"], destination=dest).status_code, 400)
        for polygon in ([[.9,.9],[1,.9],[1,1]], [[-1,-1],[1,-1],[1,1],[-1,1]]):
            self.assertEqual(self.split("preview_fragment", region=dict(region, polygon=polygon)).status_code, 400)
        self.assertEqual(self.split("preview_fragment", region=dict(region, frame="stale")).status_code, 400)
        self.client.post(f"/api/tasks/{self.task.pk}/labels/17/lifecycle/", {"action":"verify"}, content_type="application/json")
        self.assertEqual(self.split("apply_fragment", region=region, choice=candidate["key"], destination=17).status_code, 409)
        np.testing.assert_array_equal(self._read_working(), mask)

    def test_grouped_3d_points_separate_overlapping_xy_projections_and_keep_ids(self):
        mask = np.zeros(SHAPE, dtype=np.int32)
        mask[:2, 5:11, 5:15] = 5
        mask[3:, 3:14, 2:17] = 5
        mask[2, 7, 10] = 5  # one contact joining the overlapping slabs
        mask[2, 18, 18] = 5  # unmarked island
        mask[1, 17, 4] = 8
        self._seed_working_copy(mask)
        overlapping = [(7, 8), (8, 12)]
        points = [{"group": group, "z": z, "y": y, "x": x}
                  for group, z in (("A", 1), ("B", 4)) for y, x in overlapping]
        for swap in (False, True):
            seeds = [dict(point, group=("B" if point["group"] == "A" else "A"))
                     for point in points] if swap else points
            candidates = self.split("preview_two", seeds=seeds).json()["candidates"]
            self.assertTrue(candidates)
            for candidate in candidates:
                plan = self.split("apply_two", seeds=seeds, choice=candidate["key"]).json()
                after = self._apply_z_plan(mask, plan)
                fresh, = plan["new_label_ids"]
                for point in seeds:
                    self.assertEqual(after[point["z"], point["y"], point["x"]],
                                     fresh if point["group"] == "B" else 5)
                self.assertEqual(int((after == fresh).sum()), candidate["counts"][1])
                self.assertEqual(after[2, 18, 18], 5)
                np.testing.assert_array_equal(after[mask != 5], mask[mask != 5])
            if not swap:
                self.assertGreater(candidates[0]["counts"][1], candidates[0]["counts"][0])
        for invalid in (points[:2], [*points, dict(points[0], group="B")],
                        [*points, dict(points[0], z=100)]):
            self.assertEqual(self.split("preview_two", seeds=invalid).status_code, 400)
        np.testing.assert_array_equal(self._read_working(), mask)

    def test_outlines_from_two_camera_views_preview_and_apply_the_same_voxels(self):
        mask = np.zeros(SHAPE, dtype=np.int32)
        mask[:, 4:14, 3:13] = 5
        self._seed_working_copy(mask)
        original, = self.split("preview_fragment").json()["candidates"]
        matrix = np.diag([.05, .05, .05, 1])
        # First select high X, then rotate the camera to select high Y instead.
        rotated = matrix[[1, 0, 2, 3]]
        polygon = [[.33,-1],[1,-1],[1,1],[.33,1]]
        views = [{"projection": m.flatten(order="F").tolist(), "polygon": polygon}
                 for m in (matrix, rotated)]
        region = {"frame": original["frame"], "outlines": views}
        _, y, x = np.indices(SHAPE)
        refined = [views[0], dict(views[1], operation="intersect")]
        for strokes, spatial_mask in (
            (views, (x >= 10) | (y >= 11)),
            (refined, (x >= 10) & (y >= 11)),
            ([*refined, views[1]], y >= 11),
        ):
            chosen = (mask == 5) & spatial_mask
            selection = dict(region, outlines=strokes)
            for mode in ("fragment", "two"):
                preview, = self.split("preview_" + mode, region=selection).json()["candidates"]
                self.assertEqual(preview["counts"][1], chosen.sum())
                plan = self.split("apply_" + mode, region=selection, destination=0,
                                  choice=preview["key"]).json()
                expected = mask.copy()
                expected[chosen] = 0 if mode == "fragment" else plan["new_label_ids"][0]
                np.testing.assert_array_equal(self._apply_z_plan(mask, plan), expected)
        missed = dict(views[0], operation="intersect", polygon=[[-1,-1],[-.5,-1],[-.5,1],[-1,1]])
        for invalid in ([], [views[0], views[0]], [None], views * 33,
                        [refined[1]], [views[0], dict(views[0], operation="intersect")],
                        [views[0], missed], [dict(views[0], operation="invalid")]):
            self.assertEqual(self.split("preview_fragment", region=dict(region, outlines=invalid)).status_code, 400)
        np.testing.assert_array_equal(self._read_working(), mask)

    def test_manual_plane_preview_and_apply_use_the_same_full_resolution_partition(self):
        mask = np.zeros(SHAPE, dtype=np.int32)
        mask[:, 4:15, 3:17] = 5
        mask[:, 1, 1] = 19
        self._seed_working_copy(mask)
        auto = self.split("preview_two").json()["candidates"][0]
        # World-space X is local to the label bbox, regardless of viewing axis.
        plane = {"frame": auto["frame"], "normal": [1, 0, 0], "offset": 3.5}
        response = self.split("preview_two", axis="x", plane=plane)
        self.assertEqual(response.status_code, 200, response.content[:200])
        candidate, = response.json()["candidates"]
        self.assertEqual(candidate["name"], "Manual cut")
        self.assertEqual(candidate["frame"], auto["frame"])
        result = self.split("apply_two", plane=plane, choice=candidate["key"]).json()
        after = self._apply_z_plan(mask, result)
        expected = mask.copy()
        expected[:, 4:15, 3:7] = result["new_label_ids"][0]
        np.testing.assert_array_equal(after, expected)
        for invalid in (dict(plane, offset=1000), dict(plane, normal=[0,0,0]), dict(plane, frame="stale")):
            self.assertEqual(self.split("preview_two", plane=invalid).status_code, 400)
        self.assertEqual(self.split("apply_two", plane=dict(plane, offset=5.5), choice=candidate["key"]).status_code, 400)
        np.testing.assert_array_equal(self._read_working(), mask)

    def test_manual_plane_uses_physical_xyz_and_rejects_fragmented_sides(self):
        from annotation.cellable_port.binary_split import manual_partition

        mask = np.ones((5, 9, 11), dtype=bool)
        plane = {"normal": [0, 0, 1], "offset": 3.5, "frame": "parent"}
        cut = manual_partition(mask, (3,1,1), plane, "parent")
        self.assertFalse(cut[:2].any())
        self.assertTrue(cut[2:].all())
        mask[:, 3:6, 2:] = False  # A U; splitting across both arms gives three pieces.
        with self.assertRaisesRegex(ValueError, "disconnected fragments"):
            manual_partition(mask, (3,1,1), dict(plane, normal=[1,0,0]), "parent")

    def test_partition_cache_uses_image_mask_spacing_and_seeds(self):
        from unittest.mock import patch
        from annotation.cellable_port import binary_split as binary

        shape = (4, 9, 12)
        mask = np.ones(shape, dtype=bool)
        image = np.zeros(shape, dtype=np.uint8)
        spacing = (2.0, 1.0, 1.0)
        seeds = [(1, 2, 2), (2, 6, 8)]
        with patch.object(binary, "binary_candidates", wraps=binary.binary_candidates) as calculate:
            base = list(binary.cached_binary_candidates(mask, image, spacing, seeds))
            repeated = list(binary.cached_binary_candidates(mask.copy(), image.copy(), spacing, seeds))
            self.assertEqual(calculate.call_count, 1)
            for (name, child), (again, cached) in zip(base, repeated, strict=True):
                self.assertEqual(name, again)
                np.testing.assert_array_equal(child, cached)
            mask[0, 0, 0] = False
            list(binary.cached_binary_candidates(mask, image, spacing, seeds))
            image[0, 1] = 100
            list(binary.cached_binary_candidates(mask, image, spacing, seeds))
            list(binary.cached_binary_candidates(mask, image, (1.0, 1.0, 1.0), seeds))
            list(binary.cached_binary_candidates(mask, image, spacing, seeds[::-1]))
            self.assertEqual(calculate.call_count, 5)

    def test_connected_merge_previews_then_applies_exact_candidate_without_writing(self):
        mask = self._two_blobs()
        mask[2, 6, 6:15] = 5
        mask[2, 6:15, 14] = 5
        mask[-1, 3, 14] = 9
        self._seed_working_copy(mask)
        seeds = [{"z": 1, "y": 4, "x": 4}, {"z": 1, "y": 14, "x": 14}]
        for markers in ([], seeds):
            preview = self.split("preview_two", seeds=markers)
            self.assertEqual(preview.status_code, 200, preview.content[:200])
            candidates = preview.json()["candidates"]
            self.assertGreaterEqual(len(candidates), 1)
            keys = set()
            for candidate in candidates:
                self.assertNotIn(candidate["key"], keys)
                keys.add(candidate["key"])
                self.assertTrue(candidate["section"]["png"])
                self.assertEqual(len(candidate["meshes"]), 2)
                self.assertTrue(all(m["triangles"] for m in candidate["meshes"]))
                response = self.split("apply_two", choice=candidate["key"], seeds=markers)
                self.assertEqual(response.status_code, 200, response.content[:200])
                plan = response.json()
                after = self._apply_z_plan(mask, plan)
                new, = plan["new_label_ids"]
                np.testing.assert_array_equal(after[mask != 5], mask[mask != 5])
                self.assertEqual(list(candidate["counts"]), [int((after == 5).sum()), int((after == new).sum())])
                self.assertEqual(sum(candidate["counts"]), int((mask == 5).sum()))
                if markers:
                    self.assertNotEqual(after[1, 4, 4], after[1, 14, 14])
        np.testing.assert_array_equal(self._read_working(), mask)
        pending = self._verified_pending_erase(9)
        self.assertEqual(self.split("preview_two", pending_slices=pending).status_code, 409)

    def test_disconnected_and_stale_choices(self):
        from annotation.visualization.slice_io import encode_label_rle
        mask = self._two_blobs()
        self._seed_working_copy(mask)
        candidate, = self.split("preview_two").json()["candidates"]
        self.assertEqual(candidate["name"], "Disconnected pieces")
        changed = mask[0].copy()
        changed[2, 2] = 0
        pending = [{"index": 0, "shape": list(changed.shape), "runs": encode_label_rle(changed)}]
        response = self.split("apply_two", choice=candidate["key"], pending_slices=pending)
        self.assertEqual(response.status_code, 400)
        np.testing.assert_array_equal(self._read_working(), mask)
        self.assertEqual(self.split("preview_two", seeds=[{"z": 0, "y": 0, "x": 0}] * 2).status_code, 400)


class SaveRejectsAnOutOfRangeSlice(WholeVolumeOpsApiTestCase):
    """A destructive whole-slice write must not be silently redirected.

    The index used to be clamped into range, so a stale index — or one
    belonging to a different axis after a switch — painted the caller's pixels
    onto the *last* slice of the axis and destroyed whatever was labelled
    there, on a slice the user never opened.
    """

    def _put(self, index: int, label: int = 3):
        h, w = SHAPE[1], SHAPE[2]
        return self.client.put(
            f"/api/tasks/{self.task.pk}/label-ids/",
            {
                "axis": "z",
                "index": index,
                "shape": [h, w],
                "runs": [[label, 5], [0, h * w - 5]],
                "origin": "manual",
            },
            content_type="application/json",
        )

    def test_an_index_past_the_end_is_rejected(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            before = self._read_working()
            resp = self._put(SHAPE[0] + 500)
            after = self._read_working()

        self.assertEqual(resp.status_code, 400, resp.content[:300])
        # Crucially, the last slice was NOT overwritten.
        np.testing.assert_array_equal(after, before)

    def test_a_negative_index_is_rejected(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            before = self._read_working()
            resp = self._put(-4)
            after = self._read_working()

        self.assertEqual(resp.status_code, 400, resp.content[:300])
        np.testing.assert_array_equal(after, before)

    def test_a_valid_index_still_writes(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            resp = self._put(SHAPE[0] - 1, label=21)
            after = self._read_working()

        self.assertEqual(resp.status_code, 200, resp.content[:300])
        self.assertIn(21, set(int(v) for v in np.unique(after[SHAPE[0] - 1])))

    def test_save_removes_metadata_after_the_last_voxel_is_deleted(self):
        from annotation.services import (
            _load_label_metadata_store,
            set_label_slice_ids,
        )
        from annotation.visualization.slice_io import encode_label_rle

        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(np.zeros(SHAPE, dtype=np.int32))
            painted = np.zeros(SHAPE[1:], dtype=np.int32)
            painted[2:5, 2:5] = 7
            set_label_slice_ids(
                self.volume, "z", 1, list(painted.shape), encode_label_rle(painted)
            )
            store, _path = _load_label_metadata_store(self.volume)
            self.assertIn(7, store)

            empty = np.zeros_like(painted)
            set_label_slice_ids(
                self.volume, "z", 1, list(empty.shape), encode_label_rle(empty)
            )
            store, _path = _load_label_metadata_store(self.volume)

        self.assertNotIn(7, store)

    def test_stale_tab_gets_a_conflict_instead_of_overwriting_newer_work(self):
        from annotation.services import set_label_slice_ids
        from annotation.visualization.slice_io import encode_label_rle

        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            stale = self.client.get(
                f"/api/tasks/{self.task.pk}/label-ids/?axis=z&index=0"
            ).json()
            newer = np.full(SHAPE[1:], 23, dtype=np.int32)
            set_label_slice_ids(
                self.volume, "z", 0, list(newer.shape), encode_label_rle(newer)
            )
            response = self.client.put(
                f"/api/tasks/{self.task.pk}/label-ids/",
                {
                    "axis": "z",
                    "index": 0,
                    "shape": list(newer.shape),
                    "runs": [[99, int(newer.size)]],
                    "expected_revision": stale["revision"],
                },
                content_type="application/json",
            )
            after = self._read_working()

        self.assertEqual(response.status_code, 409, response.content[:300])
        self.assertEqual(response.json()["reason"], "write_conflict")
        self.assertTrue(np.all(after[0] == 23))

    def test_concurrent_slice_writes_are_serialized_without_corruption(self):
        from annotation.services import set_label_slice_ids
        from annotation.visualization.slice_io import encode_label_rle

        failures = []
        barrier = threading.Barrier(2)

        def write(index, label):
            try:
                plane = np.full(SHAPE[1:], label, dtype=np.int32)
                barrier.wait()
                set_label_slice_ids(
                    self.volume,
                    "z",
                    index,
                    list(plane.shape),
                    encode_label_rle(plane),
                )
            except Exception as exc:  # pragma: no cover - asserted below
                failures.append(exc)

        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(np.zeros(SHAPE, dtype=np.int32))
            threads = [
                threading.Thread(target=write, args=(0, 31)),
                threading.Thread(target=write, args=(1, 32)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
            after = self._read_working()

        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(failures, [])
        self.assertTrue(np.all(after[0] == 31))
        self.assertTrue(np.all(after[1] == 32))


@override_settings(MITO_TRACKING_PROVIDER="local")
class SplitComponentsReturnsPendingPlan(WholeVolumeOpsApiTestCase):
    def test_split_mints_above_all_sidecar_reserved_ids(self):
        from annotation.services import (
            _load_label_metadata_store,
            _save_label_metadata_store,
        )

        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            store, path = _load_label_metadata_store(self.volume)
            store.verify(10)
            _save_label_metadata_store(store, path)
            response = self.client.post(
                f"/api/tasks/{self.task.pk}/split-components/",
                {"label": 5},
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertTrue(all(label_id > 10 for label_id in response.json()["new_label_ids"]))

    def test_split_refuses_a_verified_target_before_planning(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            verified = self.client.post(
                f"/api/tasks/{self.task.pk}/labels/5/lifecycle/",
                {"action": "verify"},
                content_type="application/json",
            )
            self.assertEqual(verified.status_code, 200, verified.content)
            before = self._read_working().copy()
            response = self.client.post(
                f"/api/tasks/{self.task.pk}/split-components/",
                {"label": 5},
                content_type="application/json",
            )
            after = self._read_working()

        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["reason"], "verified_label_locked")
        self.assertIn("Unverify", response.json()["detail"])
        np.testing.assert_array_equal(after, before)

    def test_split_plan_relabels_without_touching_disk(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            path = self._seed_working_copy(self._two_blobs())
            before = self._read_working()
            before_mtime = path.stat().st_mtime_ns
            self.assertEqual(int((before == 5).sum()), 2 * BLOB_VOXELS)

            resp = self.client.post(
                f"/api/tasks/{self.task.pk}/split-components/",
                {"label": 5},
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 200, resp.content[:300])
            after_disk = self._read_working()
            planned = self._apply_z_plan(before, resp.json())

        self.assertEqual(path.stat().st_mtime_ns, before_mtime)
        np.testing.assert_array_equal(after_disk, before)
        # One blob keeps id 5; the other became a new id.
        new_ids = set(int(v) for v in np.unique(planned)) - {0, 9}
        self.assertGreaterEqual(len(new_ids), 2, f"expected a split, got {new_ids}")
        # Total painted voxels are conserved — a split relabels, never deletes.
        self.assertEqual(int((planned > 0).sum()), int((before > 0).sum()))
        self.assertTrue(all(item.get("before_runs") for item in resp.json()["slices"]))

    def test_split_plan_does_not_change_summary_before_save(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            before_labels = self._summary_labels()

            resp = self.client.post(
                f"/api/tasks/{self.task.pk}/split-components/",
                {"label": 5},
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 200)
            after_labels = self._summary_labels()

        self.assertEqual(after_labels, before_labels)

    def test_split_of_a_single_component_label_is_a_no_op_not_an_error(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            mask = np.zeros(SHAPE, dtype=np.int32)
            mask[0:4, 2:8, 2:8] = 7  # one connected, above-threshold blob
            self._seed_working_copy(mask)

            resp = self.client.post(
                f"/api/tasks/{self.task.pk}/split-components/",
                {"label": 7},
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 200, resp.content[:300])
            after = self._read_working()

        self.assertEqual(set(int(v) for v in np.unique(after)) - {0}, {7})

    def test_split_of_a_nonexistent_label_is_rejected(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            resp = self.client.post(
                f"/api/tasks/{self.task.pk}/split-components/",
                {"label": 4242},
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 400, resp.content[:300])

    def test_split_rejects_an_oversized_crop_before_worker_memory_spikes(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            path = self._seed_working_copy(self._two_blobs())
            before = self._read_working()
            before_mtime = path.stat().st_mtime_ns
            with mock.patch.dict("os.environ", {"MITO_TOOL_PLAN_MAX_VOXELS": "10"}):
                resp = self.client.post(
                    f"/api/tasks/{self.task.pk}/split-components/",
                    {"label": 5},
                    content_type="application/json",
                )
            after = self._read_working()

        self.assertEqual(resp.status_code, 400, resp.content[:300])
        self.assertIn("bounded tool limit", resp.json()["detail"])
        self.assertEqual(path.stat().st_mtime_ns, before_mtime)
        np.testing.assert_array_equal(after, before)

    def test_split_never_touches_the_external_source_image(self):
        before = self.image.read_bytes()
        before_mtime = self.image.stat().st_mtime_ns
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            self.client.post(
                f"/api/tasks/{self.task.pk}/split-components/",
                {"label": 5},
                content_type="application/json",
            )
        self.assertEqual(self.image.read_bytes(), before)
        self.assertEqual(self.image.stat().st_mtime_ns, before_mtime)


class WatershedReturnsPendingPlan(WholeVolumeOpsApiTestCase):
    def _store_verified_orphan(self, label_id: int) -> None:
        from annotation.services import (
            _load_label_metadata_store,
            _save_label_metadata_store,
        )

        store, path = _load_label_metadata_store(self.volume)
        store.verify(label_id)
        _save_label_metadata_store(store, path)

    def test_watershed_never_mints_a_sidecar_verified_orphan_id(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            self._store_verified_orphan(1)

            response = self.client.post(
                f"/api/tasks/{self.task.pk}/watershed/",
                {
                    "label": 5,
                    "seeds": [
                        {"z": 1, "y": 3, "x": 3},
                        {"z": 1, "y": 6, "x": 6},
                    ],
                },
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertNotIn(1, response.json()["new_label_ids"])

    def test_watershed_rejects_pending_that_already_erases_verified_disk_voxels(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            mask = self._two_blobs()
            mask[-1, 0:2, 0:2] = 7
            self._seed_working_copy(mask)
            pending = self._verified_pending_erase()
            response = self.client.post(
                f"/api/tasks/{self.task.pk}/watershed/",
                {
                    "label": 5,
                    "seeds": [
                        {"z": 1, "y": 3, "x": 3},
                        {"z": 1, "y": 6, "x": 6},
                    ],
                    "pending_slices": pending,
                },
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 409, response.content[:300])
        self.assertEqual(response.json()["reason"], "verified_label_locked")
        self.assertIn("pending edits already touch verified labels", response.json()["detail"])

    def test_watershed_plan_saves_then_new_and_unrelated_labels_verify(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            plan = self.client.post(
                f"/api/tasks/{self.task.pk}/watershed/",
                {
                    "label": 5,
                    "seeds": [
                        {"z": 1, "y": 3, "x": 3},
                        {"z": 1, "y": 6, "x": 6},
                    ],
                },
                content_type="application/json",
            )
            self.assertEqual(plan.status_code, 200, plan.content[:300])
            new_label = plan.json()["new_label_ids"][0]
            for item in plan.json()["slices"]:
                saved = self.client.put(
                    f"/api/tasks/{self.task.pk}/label-ids/",
                    {
                        "axis": plan.json()["axis"],
                        "index": item["index"],
                        "shape": item["shape"],
                        "runs": item["runs"],
                    },
                    content_type="application/json",
                )
                self.assertEqual(saved.status_code, 200, saved.content[:300])

            verified_new = self.client.post(
                f"/api/tasks/{self.task.pk}/labels/{new_label}/lifecycle/",
                {"action": "verify"},
                content_type="application/json",
            )
            verified_other = self.client.post(
                f"/api/tasks/{self.task.pk}/labels/9/lifecycle/",
                {"action": "verify"},
                content_type="application/json",
            )

        self.assertEqual(verified_new.status_code, 200, verified_new.content[:300])
        self.assertEqual(verified_other.status_code, 200, verified_other.content[:300])

    def test_labels_summary_exposes_a_sidecar_verified_orphan(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            self._store_verified_orphan(1)
            response = self.client.get(f"/api/tasks/{self.task.pk}/labels-summary/")

        self.assertEqual(response.status_code, 200, response.content[:300])
        row = next(item for item in response.json()["labels"] if item["id"] == 1)
        self.assertEqual(row["state"], "verified")
        self.assertEqual(row["voxel_count"], 0)
        self.assertEqual(response.json()["stats"]["verified"], 1)

    def test_watershed_rejects_a_plan_that_would_grow_a_verified_id(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            path = self._seed_working_copy(self._two_blobs())
            before = self._read_working().copy()
            self._store_verified_orphan(1)
            # Exercise the geometry guard independently of the reservation
            # guard by simulating a stale allocator view that omits id 1.
            with mock.patch(
                "annotation.services._reserved_label_ids", return_value={5, 9}
            ):
                response = self.client.post(
                    f"/api/tasks/{self.task.pk}/watershed/",
                    {
                        "label": 5,
                        "seeds": [
                            {"z": 1, "y": 3, "x": 3},
                            {"z": 1, "y": 6, "x": 6},
                        ],
                    },
                    content_type="application/json",
                )
            after = self._read_working()
            path_exists = path.exists()

        self.assertEqual(response.status_code, 409, response.content[:300])
        self.assertEqual(response.json()["reason"], "verified_label_locked")
        np.testing.assert_array_equal(after, before)
        self.assertTrue(path_exists)

    def test_reused_distant_label_id_uses_a_bounded_seed_local_crop(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            path = self._seed_working_copy(self._two_blobs())
            before = self._read_working()
            before_mtime = path.stat().st_mtime_ns
            with mock.patch.dict("os.environ", {"MITO_TOOL_PLAN_MAX_VOXELS": "1000"}):
                response = self.client.post(
                    f"/api/tasks/{self.task.pk}/watershed/",
                    {
                        "label": 5,
                        "seeds": [
                            {"z": 1, "y": 3, "x": 3},
                            {"z": 1, "y": 6, "x": 6},
                        ],
                    },
                    content_type="application/json",
                )
            after = self._read_working()
        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertTrue(response.json()["slices"])
        self.assertEqual(response.json()["new_label_ids"], [1])
        self.assertEqual(path.stat().st_mtime_ns, before_mtime)
        np.testing.assert_array_equal(after, before)

    def test_seed_local_crop_still_refuses_a_truly_oversized_seed_span(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            with mock.patch.dict("os.environ", {"MITO_TOOL_PLAN_MAX_VOXELS": "1000"}):
                response = self.client.post(
                    f"/api/tasks/{self.task.pk}/watershed/",
                    {
                        "label": 5,
                        "seeds": [
                            {"z": 1, "y": 3, "x": 3},
                            {"z": 1, "y": 16, "x": 16},
                        ],
                    },
                    content_type="application/json",
                )
        self.assertEqual(response.status_code, 400, response.content[:300])
        self.assertIn("Z×Y×X", response.json()["detail"])


@override_settings(MITO_TRACKING_PROVIDER="local")
class MergeLabelsReturnsPendingPlan(WholeVolumeOpsApiTestCase):
    def test_merge_rejects_pending_that_already_erases_verified_disk_voxels(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            mask = self._two_blobs()
            mask[-1, 0:2, 0:2] = 7
            self._seed_working_copy(mask)
            pending = self._verified_pending_erase()
            response = self.client.post(
                f"/api/tasks/{self.task.pk}/merge-labels/",
                {"a": 5, "b": 9, "pending_slices": pending},
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 409, response.content[:300])
        self.assertEqual(response.json()["reason"], "verified_label_locked")
        self.assertIn("pending edits already touch verified labels", response.json()["detail"])

    def test_merge_plan_removes_absorbed_label_without_touching_disk(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            path = self._seed_working_copy(self._two_blobs())
            before = self._read_working()
            before_mtime = path.stat().st_mtime_ns
            self.assertEqual(set(int(v) for v in np.unique(before)) - {0}, {5, 9})

            resp = self.client.post(
                f"/api/tasks/{self.task.pk}/merge-labels/",
                {"a": 5, "b": 9},
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 200, resp.content[:300])
            after_disk = self._read_working()
            planned = self._apply_z_plan(before, resp.json())

        self.assertEqual(path.stat().st_mtime_ns, before_mtime)
        np.testing.assert_array_equal(after_disk, before)
        # Merge keeps the smaller id; 9 is gone entirely.
        self.assertEqual(set(int(v) for v in np.unique(planned)) - {0}, {5})
        # Voxels are moved, not discarded.
        self.assertEqual(int((planned == 5).sum()), int((before > 0).sum()))

    def test_neighbor_merge_keeps_explicit_focus_without_writing(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            before = self._read_working()
            url = f"/api/tasks/{self.task.pk}/merge-labels/"
            resp = self.client.post(url, {"a": 9, "b": 5, "keep_label": 9}, content_type="application/json")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual((resp.json()["kept_label"], resp.json()["removed_label"]), (9, 5))
            np.testing.assert_array_equal(self._apply_z_plan(before, resp.json()), np.where(before == 5, 9, before))
            np.testing.assert_array_equal(self._read_working(), before)
            invalid = self.client.post(url, {"a": 9, "b": 5, "keep_label": 23}, content_type="application/json")
            self.assertEqual(invalid.status_code, 400)

    def test_merged_away_label_stays_in_summary_until_save(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            self.assertIn(9, self._summary_labels())

            resp = self.client.post(
                f"/api/tasks/{self.task.pk}/merge-labels/",
                {"a": 5, "b": 9},
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 200)
            after_labels = self._summary_labels()

        self.assertIn(9, after_labels)
        self.assertIn(5, after_labels)

    def test_merge_keeps_the_smaller_id_regardless_of_argument_order(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            resp = self.client.post(
                f"/api/tasks/{self.task.pk}/merge-labels/",
                {"a": 9, "b": 5},  # reversed
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 200, resp.content[:300])
            before = self._read_working()
            planned = self._apply_z_plan(before, resp.json())

        self.assertEqual(set(int(v) for v in np.unique(planned)) - {0}, {5})

    def test_merge_rejects_the_old_directed_body(self):
        """A stale client must fail loudly rather than merge the wrong way."""
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            resp = self.client.post(
                f"/api/tasks/{self.task.pk}/merge-labels/",
                {"source": 9, "target": 5},
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 400)

    def test_merge_of_a_nonexistent_label_is_rejected(self):
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            resp = self.client.post(
                f"/api/tasks/{self.task.pk}/merge-labels/",
                {"a": 5, "b": 4242},
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 400, resp.content[:300])

    def test_merge_does_not_promote_the_working_copy_to_the_official_label(self):
        """Whole-volume ops write the draft; approval is the only promotion."""
        official = self.external / "approved.tif"
        tifffile.imwrite(str(official), np.zeros(SHAPE, dtype=np.uint16))
        self.volume.label_path = str(official)
        self.volume.save(update_fields=["label_path"])
        before = official.read_bytes()

        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            resp = self.client.post(
                f"/api/tasks/{self.task.pk}/merge-labels/",
                {"a": 5, "b": 9},
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 200)

        self.volume.refresh_from_db()
        self.assertEqual(self.volume.label_path, str(official))
        self.assertEqual(official.read_bytes(), before)

    def test_merge_requires_edit_permission(self):
        other = User.objects.create_user(username="stranger", password="x")
        self.client.force_login(other)
        with override_settings(MITO_DATA_ROOT=self.root.resolve()):
            self._seed_working_copy(self._two_blobs())
            resp = self.client.post(
                f"/api/tasks/{self.task.pk}/merge-labels/",
                {"a": 5, "b": 9},
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 403)
