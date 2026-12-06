"""A replaced volume file is re-read even when the copy kept the old mtime."""

import os
import tempfile
from pathlib import Path

import numpy as np
import tifffile
from django.test import SimpleTestCase

from core.utils import clear_header_cache, inspect_volume_voxel_size


def _imagej(path: Path, z_nm: float, size: int) -> None:
    tifffile.imwrite(path, np.zeros((3, size, size), dtype=np.uint8), imagej=True,
                     resolution=(1 / 16, 1 / 16),
                     metadata={"axes": "ZYX", "unit": "nm", "spacing": z_nm})


class HeaderCacheTests(SimpleTestCase):
    def setUp(self):
        clear_header_cache()

    def test_replacement_that_keeps_the_mtime_is_picked_up(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "image.tif"
            staged = Path(root) / "staged.tif"
            _imagej(path, 30, 8)
            self.assertAlmostEqual(inspect_volume_voxel_size(path)[0], 0.030)
            stamp = os.stat(path)
            # ``cp -p`` / ``rsync -t``: new content, the old file's mtime.
            _imagej(staged, 50, 16)
            os.utime(staged, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            os.replace(staged, path)
            self.assertAlmostEqual(inspect_volume_voxel_size(path)[0], 0.050)
