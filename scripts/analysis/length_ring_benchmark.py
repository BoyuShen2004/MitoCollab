"""Benchmark the length method on rings, almost-closed rings, C shapes, hooks and U shapes.

    python scripts/analysis/length_ring_benchmark.py [--csv rows.csv] [--workers N]

Synthetic round tubes of known centreline length on (30, 8, 8) nm voxels, measured with the
code the deliveries use (``annotation.morphology``). Needs no database. It changes nothing;
the results are in docs/engineering/stitching.md ("Rings and hooks").

True length: an open shape's centreline plus one radius at each end (tip to tip, as the method
measures it); a closed ring's full centreline circumference, pi x centreline diameter.
"""

import argparse
import csv
import itertools
import math
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from annotation.morphology import (  # noqa: E402
    cable_nm,
    mask_topology,
    trace_length,
    unique_edges,
)

VOXEL = np.array([30.0, 8.0, 8.0])
STEP = 1.0                              # nm between centreline samples
WIDTHS, DIAMETERS = (150.0, 200.0, 300.0), (400.0, 600.0, 800.0)
GAPS = (40.0, 100.0)                    # nm of background between the tips of an almost-closed ring
# The shape's plane, as rotations (degrees) about X then about Z, after a turn within the plane.
ORIENTATIONS = {"XY": (0, 0, 20), "XZ": (90, 0, 20), "tilt 45": (45, 0, 70), "oblique": (60, 35, 130)}


def arc(radius, degrees, start=0.0):
    t = np.radians(np.linspace(start, start + degrees, max(2, int(radius * math.radians(degrees) / STEP) + 1)))
    return np.stack([radius * np.cos(t), radius * np.sin(t)], axis=1)


def leg(a, b):
    a, b = np.asarray(a, float), np.asarray(b, float)
    return np.linspace(a, b, max(2, int(np.linalg.norm(b - a) / STEP) + 1))


def shapes(width, diameter):
    """``{name: (2-D centreline, closed)}``."""
    r = diameter / 2
    opening = lambda gap: 2 * math.degrees(math.asin((width + gap) / diameter))      # noqa: E731
    down = lambda x, length: leg((x, -length), (x, 0.0))[:-1]            # noqa: E731
    return {
        "straight": (leg((0, 0), (math.pi * diameter, 0)), False),
        "closed ring": (arc(r, 360.0)[:-1], True),
        **{f"almost closed, {gap:g} nm gap": (arc(r, 360.0 - opening(gap)), False) for gap in GAPS},
        "C (240 deg)": (arc(r, 240.0), False),
        "U": (np.concatenate([down(r, 400.0), arc(r, 180.0), down(-r, 400.0)[::-1]]), False),
        "hook": (np.concatenate([down(r, 1000.0), arc(r, 180.0)]), False),
    }


def place(curve, orientation):
    about_x, about_z, turn = (math.radians(a) for a in ORIENTATIONS[orientation])
    points = np.stack([np.zeros(len(curve)), curve[:, 1], curve[:, 0]], axis=1)      # Z, Y, X

    def rotate(p, i, j, angle):
        out = p.copy()
        out[:, i] = math.cos(angle) * p[:, i] - math.sin(angle) * p[:, j]
        out[:, j] = math.sin(angle) * p[:, i] + math.cos(angle) * p[:, j]
        return out

    return rotate(rotate(rotate(points, 1, 2, turn), 0, 1, about_x), 1, 2, about_z)


def solid(curve, radius, pad=4):
    """``(mask, curve in the mask's nm coordinates)`` of a round tube round ``curve``."""
    curve = curve - curve.min(axis=0) + radius + pad * VOXEL + (7.0, 3.0, 2.0)
    shape = np.ceil((curve.max(axis=0) + radius + pad * VOXEL) / VOXEL).astype(int) + 1
    centres = np.indices(shape).reshape(3, -1).T * VOXEL
    return (cKDTree(curve).query(centres, distance_upper_bound=radius)[0] <= radius).reshape(shape), curve


def walk(points, edges):
    """Mid-points and lengths of the line cut into pieces of at most 2 nm, and each piece's ends."""
    a, b = points[edges[:, 0]], points[edges[:, 1]]
    starts, stops = [], []
    for p, q in zip(a, b):
        cuts = np.linspace(0.0, 1.0, max(1, math.ceil(np.linalg.norm(q - p) / 2.0)) + 1)[:, None]
        line = p + cuts * (q - p)
        starts.append(line[:-1])
        stops.append(line[1:])
    return np.concatenate(starts), np.concatenate(stops)


def coverage(points, edges, curve, closed, mask):
    """How the line lies on the true centreline (nm): how much of it is covered at all, how much
    is covered more than once, and how much of the line itself lies outside the object."""
    starts, stops = walk(points, edges)
    tree, n = cKDTree(curve), len(curve)
    i, j = tree.query(starts)[1], tree.query(stops)[1]
    span = j - i
    if closed:
        span = (span + n // 2) % n - n // 2
    passes = np.zeros(n)
    for first, step in zip(i, span):
        if abs(step) > 60:              # the line jumps to another part of the shape
            continue
        low = min(first, first + step)
        passes[np.arange(low, low + abs(step)) % n] += 1
    middle = np.rint((starts + stops) / 2 / VOXEL).astype(int)
    inside = ((middle >= 0) & (middle < mask.shape)).all(axis=1)
    inside[inside] = mask[tuple(middle[inside].T)]
    lengths = np.linalg.norm(stops - starts, axis=1)
    covered, twice = (passes > 0).sum() * STEP, np.maximum(passes - 1, 0).sum() * STEP
    return float(covered), float(twice), float(lengths[~inside].sum())


def repeated_voxels(points, order, width):
    """Voxels an ordered line enters, leaves, and enters again more than ``width`` nm of path later."""
    line = points[order]
    along = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(line, axis=0), axis=1))])
    if not along[-1]:
        return 0
    at = np.arange(0.0, along[-1], 2.0)
    path = np.stack([np.interp(at, along, line[:, a]) for a in range(3)], axis=1)
    seen: dict[tuple, float] = {}
    again = set()
    for s, voxel in zip(at, map(tuple, np.rint(path / VOXEL).astype(int).tolist())):
        if s - seen.get(voxel, s) > width:
            again.add(voxel)
        seen[voxel] = s
    return len(again)


def measure(case):
    """The rows of every shape at one ``(width, diameter, orientation)``."""
    width, diameter, orientation = case
    rows = []
    for name, (flat, closed) in shapes(width, diameter).items():
        mask, curve = solid(place(flat, orientation), width / 2)
        true = float(np.linalg.norm(np.diff(curve, axis=0), axis=1).sum())
        true += float(np.linalg.norm(curve[0] - curve[-1])) if closed else width
        trace = trace_length(mask, VOXEL)
        edges = unique_edges(trace.edges)
        final_edges = trace.final_edges
        raw, corrected = trace.length_nm, cable_nm(trace.final, final_edges)
        degree = np.bincount(edges.ravel())
        covered, twice, outside = coverage(trace.final, final_edges, curve, closed, mask)
        _, twice_before, _ = coverage(trace.smoothed, edges, curve, closed, mask)
        covered_raw, _, _ = coverage(trace.vertices, edges, curve, closed, mask)
        centreline = true if closed else true - width
        rows.append({
            "shape": name, "width_nm": width, "diameter_nm": diameter, "orientation": orientation,
            "true_nm": true, "raw_nm": raw, "corrected_nm": corrected, "raw_ratio": raw / true,
            "corrected_ratio": corrected / true, "smoothed_ratio": cable_nm(trace.smoothed, trace.edges) / true,
            "end_to_end_nm": float(np.linalg.norm(trace.final[trace.main[0]] - trace.final[trace.main[-1]])),
            "method": trace.method,
            "branch_points": int((degree >= 3).sum()), "holes": mask_topology(mask).holes,
            "raw_covered": covered_raw / centreline, "covered": covered / centreline, "twice_nm": twice,
            "twice_before_caps_nm": twice_before, "outside_nm": outside,
            "repeated_voxels": repeated_voxels(trace.final, trace.main, width),
        })
    return rows


def summary(rows):
    print("| Shape | n | Raw / true, median (min-max) | Corrected / true, median (min-max) | Corrected > raw | "
          "Centreline covered: raw, corrected (median) | > 50 nm covered twice (before caps) | "
          "> 10 nm of line outside | Voxels entered twice | centre_curve, wavefront |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for name in dict.fromkeys(r["shape"] for r in rows):
        group = [r for r in rows if r["shape"] == name]
        spread = lambda key: "{:.2f} ({:.2f}-{:.2f})".format(                      # noqa: E731
            *(f([r[key] for r in group]) for f in (np.median, min, max)))
        count = lambda test: sum(map(test, group))                                 # noqa: E731
        print(f"| {name} | {len(group)} | {spread('raw_ratio')} | {spread('corrected_ratio')} "
              f"| {count(lambda r: r['corrected_nm'] > r['raw_nm'])} "
              f"| {np.median([r['raw_covered'] for r in group]):.0%}, {np.median([r['covered'] for r in group]):.0%} "
              f"| {count(lambda r: r['twice_nm'] > 50)} ({count(lambda r: r['twice_before_caps_nm'] > 50)}) "
              f"| {count(lambda r: r['outside_nm'] > 10)} | {count(lambda r: r['repeated_voxels'] > 0)} "
              f"| {count(lambda r: r['method'] == 'centre_curve')}, {count(lambda r: r['method'] == 'wavefront')} |")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--csv", help="also write one row per object to this file")
    parser.add_argument("--workers", type=int, default=4, help="processes (default 4)")
    args = parser.parse_args()
    with ProcessPoolExecutor(args.workers) as pool:
        results = [row for rows in pool.map(measure, itertools.product(WIDTHS, DIAMETERS, ORIENTATIONS))
                   for row in rows]
    summary(results)
    if args.csv:
        with open(args.csv, "w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(results[0]))
            writer.writeheader()
            writer.writerows(results)
