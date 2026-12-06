#!/usr/bin/env python3
"""How much do downstream measurements move between two labelings of one region?

Compare two label volumes of the **same** region — for example an automatic
segmentation and its proofread result, or a proofread result and MitoEM 2.0
ground truth — and report, for each:

* the number of instances,
* each instance's volume in nm³ (voxel count × anisotropic voxel size),
* each instance's skeleton length in nm (TEASAR via kimimaro — the exact
  implementation the Measurements extension uses,
  ``backend/annotation/measurements.py``; nothing is re-implemented here),
* whether the instance touches the volume boundary. A touching instance is
  truncated by the crop, so its volume and length are lower bounds; the summary
  counts and describes those separately from interior instances.

This shows how sensitive the measurements are to label errors. It is not a
biological finding.

Outputs, in ``--out-dir``:

* ``instances.csv`` — one row per instance per labeling;
* ``summary.json`` — counts and distribution statistics per labeling;
* ``volume_distribution.svg`` and ``length_distribution.svg`` — empirical CDFs
  of interior instances, both labelings on one log-scaled axis.

Example::

    venv/bin/python scripts/analysis/proofreading_sensitivity.py \\
        --label auto=/data/region1_auto.tif \\
        --label proofread=/data/region1_proofread.tif \\
        --voxel-size 30 8 8 --out-dir ~/sensitivity/region1

Reads the label files only; never writes to them.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from annotation.measurements import (  # noqa: E402  (path set up above)
    DUST_SIZE,
    measure_label_volume,
    validate_voxel_size,
)


@dataclass(frozen=True)
class InstanceRow:
    labeling: str
    label_id: int
    voxel_count: int
    volume_nm3: float
    skeleton_length_nm: float | None
    touches_boundary: bool
    skipped_reason: str = ""


def measure(name: str, path: Path, voxel_size_zyx, *, dust_size: int,
            max_crop_voxels: int | None) -> list[InstanceRow]:
    """Measure every instance in one label volume."""
    vz, vy, vx = validate_voxel_size(voxel_size_zyx)
    voxel_nm3 = vz * vy * vx
    rows = []
    for m in measure_label_volume(
        path, (vz, vy, vx), dust_size=dust_size, max_crop_voxels=max_crop_voxels
    ):
        rows.append(
            InstanceRow(
                labeling=name,
                label_id=m.label_id,
                voxel_count=m.voxel_count,
                volume_nm3=m.voxel_count * voxel_nm3,
                skeleton_length_nm=(
                    None if m.skeleton_length_um is None else m.skeleton_length_um * 1000.0
                ),
                touches_boundary=m.touches_edge,
                skipped_reason=m.skipped_reason or "",
            )
        )
    return rows


def describe(values: list[float]) -> dict:
    """Count, median and quartiles (None when empty)."""
    values = sorted(v for v in values if v is not None)
    if not values:
        return {"n": 0, "median": None, "q1": None, "q3": None, "min": None, "max": None}
    if len(values) == 1:
        q1 = q3 = values[0]
    else:
        q1, _q2, q3 = statistics.quantiles(values, n=4, method="inclusive")
    return {
        "n": len(values),
        "median": statistics.median(values),
        "q1": q1,
        "q3": q3,
        "min": values[0],
        "max": values[-1],
    }


def summarize(rows: list[InstanceRow]) -> dict:
    interior = [r for r in rows if not r.touches_boundary]
    boundary = [r for r in rows if r.touches_boundary]
    return {
        "instances": len(rows),
        "interior_instances": len(interior),
        "boundary_instances": len(boundary),
        "skeleton_skipped": sum(1 for r in rows if r.skeleton_length_nm is None),
        "volume_nm3": {
            "interior": describe([r.volume_nm3 for r in interior]),
            "boundary": describe([r.volume_nm3 for r in boundary]),
            "all": describe([r.volume_nm3 for r in rows]),
        },
        "skeleton_length_nm": {
            "interior": describe([r.skeleton_length_nm for r in interior]),
            "boundary": describe([r.skeleton_length_nm for r in boundary]),
            "all": describe([r.skeleton_length_nm for r in rows]),
        },
    }


# --- plotting (dependency-free SVG) ------------------------------------------

_COLORS = ["#1f6fb2", "#d1495b", "#2a9d8f", "#e9a03b"]


def ecdf_svg(series: dict[str, list[float]], *, title: str, x_label: str) -> str:
    """Empirical CDFs of positive values on a log10 x axis, as an SVG string."""
    width, height = 640, 400
    left, right, top, bottom = 70, 20, 40, 60
    plot_w, plot_h = width - left - right, height - top - bottom
    positive = {k: sorted(v for v in vals if v and v > 0) for k, vals in series.items()}
    all_values = [v for vals in positive.values() for v in vals]
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="sans-serif" font-size="12">',
        f'<rect width="{width}" height="{height}" fill="white"/>',
        f'<text x="{width / 2}" y="22" text-anchor="middle" font-size="14">{title}</text>',
    ]
    if not all_values:
        parts.append(f'<text x="{width / 2}" y="{height / 2}" text-anchor="middle">no data</text>')
        parts.append("</svg>")
        return "\n".join(parts)
    lo = math.floor(math.log10(min(all_values)))
    hi = math.ceil(math.log10(max(all_values)))
    if hi == lo:
        hi = lo + 1

    def sx(value: float) -> float:
        return left + (math.log10(value) - lo) / (hi - lo) * plot_w

    def sy(fraction: float) -> float:
        return top + (1 - fraction) * plot_h

    parts.append(
        f'<rect x="{left}" y="{top}" width="{plot_w}" height="{plot_h}" '
        'fill="none" stroke="#999"/>'
    )
    for decade in range(lo, hi + 1):
        x = sx(10 ** decade)
        parts.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top + plot_h}" stroke="#eee"/>')
        parts.append(
            f'<text x="{x:.1f}" y="{top + plot_h + 16}" text-anchor="middle">1e{decade}</text>'
        )
    for fraction in (0, 0.25, 0.5, 0.75, 1.0):
        y = sy(fraction)
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left + plot_w}" y2="{y:.1f}" stroke="#eee"/>')
        parts.append(f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end">{fraction:g}</text>')
    parts.append(
        f'<text x="{left + plot_w / 2}" y="{height - 18}" text-anchor="middle">{x_label}</text>'
    )
    parts.append(
        f'<text x="18" y="{top + plot_h / 2}" text-anchor="middle" '
        f'transform="rotate(-90 18 {top + plot_h / 2})">cumulative fraction of instances</text>'
    )
    for i, (name, values) in enumerate(positive.items()):
        color = _COLORS[i % len(_COLORS)]
        if values:
            n = len(values)
            points = [f"{sx(values[0]):.1f},{sy(0):.1f}"]
            for k, value in enumerate(values, start=1):
                points.append(f"{sx(value):.1f},{sy((k - 1) / n):.1f}")
                points.append(f"{sx(value):.1f},{sy(k / n):.1f}")
            parts.append(
                f'<polyline points="{" ".join(points)}" fill="none" stroke="{color}" '
                'stroke-width="2"/>'
            )
        ly = top + 16 + i * 18
        parts.append(f'<rect x="{left + 10}" y="{ly - 9}" width="12" height="3" fill="{color}"/>')
        parts.append(f'<text x="{left + 28}" y="{ly - 4}">{name} (n={len(values)})</text>')
    parts.append("</svg>")
    return "\n".join(parts)


# --- CLI ----------------------------------------------------------------------

def parse_label_arg(raw: str) -> tuple[str, Path]:
    if "=" not in raw:
        raise argparse.ArgumentTypeError("--label takes NAME=PATH")
    name, path = raw.split("=", 1)
    if not name or not path:
        raise argparse.ArgumentTypeError("--label takes NAME=PATH")
    return name, Path(path).expanduser()


def run(labelings: list[tuple[str, Path]], voxel_size_zyx, out_dir: Path, *,
        dust_size: int = DUST_SIZE, max_crop_voxels: int | None = None) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    all_rows: list[InstanceRow] = []
    summary = {"voxel_size_nm_zyx": list(voxel_size_zyx), "dust_size": dust_size, "labelings": {}}
    for name, path in labelings:
        rows = measure(name, path, voxel_size_zyx, dust_size=dust_size,
                       max_crop_voxels=max_crop_voxels)
        all_rows.extend(rows)
        summary["labelings"][name] = {"path": str(path), **summarize(rows)}

    with open(out_dir / "instances.csv", "w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "labeling", "label_id", "voxel_count", "volume_nm3",
            "skeleton_length_nm", "touches_boundary", "skipped_reason",
        ])
        for r in all_rows:
            writer.writerow([
                r.labeling, r.label_id, r.voxel_count, f"{r.volume_nm3:.6g}",
                "" if r.skeleton_length_nm is None else f"{r.skeleton_length_nm:.6g}",
                int(r.touches_boundary), r.skipped_reason,
            ])
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2))

    interior = {name: [r for r in all_rows if r.labeling == name and not r.touches_boundary]
                for name, _ in labelings}
    (out_dir / "volume_distribution.svg").write_text(ecdf_svg(
        {n: [r.volume_nm3 for r in rows] for n, rows in interior.items()},
        title="Instance volume (interior instances)", x_label="volume (nm³, log scale)",
    ))
    (out_dir / "length_distribution.svg").write_text(ecdf_svg(
        {n: [r.skeleton_length_nm for r in rows] for n, rows in interior.items()},
        title="Skeleton length (interior instances)", x_label="skeleton length (nm, log scale)",
    ))
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--label", action="append", type=parse_label_arg, required=True,
                        metavar="NAME=PATH",
                        help="a label volume (TIFF/HDF5/NIfTI); give two or more")
    parser.add_argument("--voxel-size", nargs=3, type=float, required=True,
                        metavar=("Z", "Y", "X"), help="voxel size in nm, z y x")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--dust-size", type=int, default=DUST_SIZE,
                        help=f"skeletonization dust threshold in voxels (default {DUST_SIZE}, "
                             "same as Measurements)")
    parser.add_argument("--max-crop-voxels", type=int, default=None,
                        help="skip skeletons whose crop exceeds this many voxels")
    args = parser.parse_args(argv)
    if len(args.label) < 2:
        parser.error("give at least two --label NAME=PATH volumes to compare")
    names = [name for name, _ in args.label]
    if len(set(names)) != len(names):
        parser.error("--label names must be distinct")
    summary = run(args.label, tuple(args.voxel_size), args.out_dir.expanduser(),
                  dust_size=args.dust_size, max_crop_voxels=args.max_crop_voxels)
    for name, block in summary["labelings"].items():
        vol = block["volume_nm3"]["interior"]
        length = block["skeleton_length_nm"]["interior"]
        print(f"{name}: {block['instances']} instances "
              f"({block['boundary_instances']} touch the boundary); interior median "
              f"volume {vol['median']} nm³, median length {length['median']} nm")
    print(f"wrote {args.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
