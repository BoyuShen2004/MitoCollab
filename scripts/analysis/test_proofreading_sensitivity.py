"""Synthetic checks for proofreading_sensitivity.py.

Run with the dev environment's Python:

    venv/bin/python -m pytest scripts/analysis/test_proofreading_sensitivity.py
"""

import csv
import json
import sys
from pathlib import Path

import numpy as np
import tifffile

sys.path.insert(0, str(Path(__file__).resolve().parent))

import proofreading_sensitivity as ps  # noqa: E402

VOXEL = (30.0, 8.0, 8.0)  # nm, z y x
SHAPE = (12, 40, 40)


def _write(path: Path, mask: np.ndarray) -> Path:
    tifffile.imwrite(path, mask.astype(np.uint16))
    return path


def _proofread() -> np.ndarray:
    mask = np.zeros(SHAPE, dtype=np.uint16)
    mask[3:7, 10:15, 10:16] = 1   # interior: 4*5*6 = 120 voxels
    mask[3:7, 25:30, 20:26] = 2   # interior: 120 voxels
    mask[0:4, 0:6, 30:36] = 3     # touches z=0 and y=0: truncated
    return mask


def test_volume_uses_anisotropic_voxel_size(tmp_path):
    rows = ps.measure("p", _write(tmp_path / "p.tif", _proofread()), VOXEL,
                      dust_size=0, max_crop_voxels=None)
    by_id = {r.label_id: r for r in rows}
    assert by_id[1].voxel_count == 120
    assert by_id[1].volume_nm3 == 120 * 30 * 8 * 8
    assert by_id[1].skeleton_length_nm is not None and by_id[1].skeleton_length_nm > 0


def test_boundary_instances_are_flagged_and_summarised_apart(tmp_path):
    rows = ps.measure("p", _write(tmp_path / "p.tif", _proofread()), VOXEL,
                      dust_size=0, max_crop_voxels=None)
    flags = {r.label_id: r.touches_boundary for r in rows}
    assert flags == {1: False, 2: False, 3: True}
    summary = ps.summarize(rows)
    assert summary["instances"] == 3
    assert summary["interior_instances"] == 2
    assert summary["boundary_instances"] == 1
    assert summary["volume_nm3"]["interior"]["n"] == 2
    assert summary["volume_nm3"]["interior"]["median"] == 120 * 30 * 8 * 8


def test_run_compares_two_labelings_and_writes_outputs(tmp_path):
    proofread = _proofread()
    auto = proofread.copy()
    auto[auto == 2] = 1  # a false merge: objects 1 and 2 share one id
    out = tmp_path / "out"
    summary = ps.run(
        [("auto", _write(tmp_path / "a.tif", auto)),
         ("proofread", _write(tmp_path / "p.tif", proofread))],
        VOXEL, out, dust_size=0,
    )
    assert summary["labelings"]["auto"]["instances"] == 2
    assert summary["labelings"]["proofread"]["instances"] == 3
    assert summary["labelings"]["auto"]["volume_nm3"]["interior"]["median"] == 240 * 30 * 8 * 8

    with open(out / "instances.csv") as handle:
        rows = list(csv.DictReader(handle))
    assert {r["labeling"] for r in rows} == {"auto", "proofread"}
    assert len(rows) == 5
    assert json.loads((out / "summary.json").read_text())["voxel_size_nm_zyx"] == list(VOXEL)
    for name in ("volume_distribution.svg", "length_distribution.svg"):
        text = (out / name).read_text()
        assert text.startswith("<svg") and "auto (n=1)" in text and "proofread (n=2)" in text


def test_label_argument_parsing():
    assert ps.parse_label_arg("auto=/x/y.tif") == ("auto", Path("/x/y.tif"))
