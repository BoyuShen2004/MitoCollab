"""Morphology features of one object's binary (Z, Y, X) mask.

Used by stitching phase 6 (``stitch_measure``), ``measure_volume`` and the
website's measurements. The skeleton is the same TEASAR skeleton the cable
length comes from (one skeletonisation per object); everything else is computed
from the mask.

**One piece.** Everything here describes the object's largest connected piece
(voxels that share a face, edge or corner). ``pieces`` and
``outside_largest_frac`` say what that leaves out; ``fragmented`` flags an
object with ``FRAGMENTED_SHARE`` or more outside it. Volumes and voxel counts
are not computed here and are of the whole object.

- **Width** at a point of the object's centreline is the diameter of the
  largest sphere centred there that fits inside: twice the Euclidean distance
  to the nearest background voxel, with the anisotropic voxel size applied
  (not kimimaro's skeleton radius). Mean, median and minimum are taken along
  the smoothed centreline carried to the tips, without the tips themselves;
  an object too short to have anything between its tips has one width, its
  largest inscribed diameter. On a flattened object the width is the thin
  dimension. See ``centreline_widths_nm`` and ``width_stats_nm``.
- **Smoothed length** is the cable length of the same skeleton after each
  branch is smoothed along its path. The raw cable length follows voxel
  centres, so it zigzags and staircases; see ``smoothed_cable_length_nm``.
  Its ends are carried to the tips, and where the result leaves the object,
  turns back through it or misses an end, another line is used: the rules are
  in ``correct_line``, the wavefront line in ``annotation.wavefront``.
- **Branch points / endpoints** are skeleton vertices of degree >= 3 / 1.
- **Tortuosity** is the smoothed length of the longest path through the
  skeleton / the straight distance between that path's two ends. Branches off
  the path do not count.
- **Surface area** is the marching-cubes surface of the mask after a Gaussian
  of ``SURFACE_SIGMA_NM`` nm (the same physical width on every axis, whatever
  the voxel size), cut at the level that keeps the object's voxel volume (see
  ``surface_mesh``).
- **Sphericity** is ``pi^(1/3) (6 V)^(2/3) / A`` (1 for a sphere), with ``V``
  and ``A`` the volume and area of that one surface. By the isoperimetric
  inequality no closed surface encloses more volume than a sphere of the same
  area, so it cannot exceed 1.

Surface error on analytic shapes (sphere, capsule of aspect 3, prolate 2.5:1
and oblate 1:2.5 spheroids, each with its axis along X and along Z, three
sub-voxel offsets; 21 objects per size) at (30, 8, 8) nm, area measured /
exact - 1, mean (min..max), and the largest sphericity measured:

=========  ==========================  =====  ========================  =====
voxels     before (morphology/6)       sph.   since morphology/7        sph.
=========  ==========================  =====  ========================  =====
200        -24.6 % (-56.0 .. +12.1 %)  1.904  -7.4 % (-16.9 .. +5.5 %)  0.984
500        -16.3 % (-57.6 .. -6.8 %)   1.878  -3.0 % (-8.5 .. +3.1 %)   0.991
2,000      -3.6 % (-11.4 .. +1.4 %)    1.032  -0.3 % (-3.6 .. +3.9 %)   0.993
10,000     +0.1 % (-2.2 .. +1.2 %)     0.994  +0.2 % (-1.2 .. +1.7 %)   0.993
50,000     +1.5 % (-0.2 .. +4.0 %)     0.985  +0.6 % (-0.2 .. +1.9 %)   0.994
200,000    +2.0 % (+0.3 .. +4.8 %)     0.980  +0.8 % (+0.1 .. +2.1 %)   0.993
=========  ==========================  =====  ========================  =====

The full tables (also at isotropic 8 nm voxels) and how they were made are in
``docs/engineering/stitching.md`` ("Surface area and sphericity").

Voxel size is in nm, (Z, Y, X), and is applied exactly once here. The part of
the object inside the mask array is measured as a closed solid: everything
outside the array counts as background. The definitions and their limits are
in ``docs/engineering/stitching.md`` ("Morphology").
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

import dijkstra3d
import numpy as np
import scipy.ndimage as ndi
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components, dijkstra
from scipy.spatial import cKDTree

from annotation.measurements import BORDER_PAD, DUST_SIZE, TEASAR_CONST_NM, skeletonize_mask, validate_voxel_size
from annotation.third_party.em_erl_skel import cable_length
from annotation.wavefront import (
    CONNECTED,
    Span,
    distance_inside,
    end_line,
    inside,
    length_outside_nm,
    line_voxels,
    nearest_voxel,
    path_length_nm,
    resample,
    ring_line,
    smooth_path,
    span,
    wavefront_line,
)
from annotation.wavefront import spread as _spread

# Gaussian smoothing (nm, the same on every axis) of the mask before marching cubes; see
# ``surface_mesh``. The raw voxel staircase overestimates area by 10-15 % on average at (30, 8, 8) nm.
# 16 nm was chosen on the analytic shapes in the module docstring: 12 nm leaves +2 to +4 % of
# staircase on large objects, 20 nm and more shrink small ones (see docs/engineering/stitching.md).
SURFACE_SIGMA_NM = 16.0
MORPHOLOGY_FIELDS = ("width_mean_nm", "width_median_nm", "width_min_nm", "width_max_nm", "branch_points",
                     "endpoints", "longest_path_um", "end_to_end_um", "tortuosity", "surface_area_um2",
                     "sphericity", "length_smoothed_um", "longest_path_smoothed_um", "short_object",
                     "length_method",
                     # Added later; new columns go at the end.
                     "surface_volume_um3",
                     "n_pieces", "outside_largest_frac", "fragmented")
# An object with at least this share of its voxels outside its largest connected piece is flagged
# ``fragmented``: lengths, widths and surface describe that piece only.
FRAGMENTED_SHARE = 0.05
# Smoothed length: moving average over this much path (nm), applied this many times.
SMOOTH_WINDOW_NM = 200.0
SMOOTH_PASSES = 2
# Skeleton points are voxel centres; the true centreline can sit up to half a
# voxel away. The radius is the best of the point and its half-voxel shifts.
# Width: a point is in a tip when its inscribed sphere, enlarged this many times, reaches the end
# of the centreline (see ``_tips``). 1 is exact on a perfect capsule; the rest is for voxel noise.
END_CAP_FACTOR = 1.2
WIDTH_STEP_FACTOR = 1 / 12  # the centreline is sampled every this many radii (at least one voxel) ...
WIDTH_REACH_FACTOR = 0.5    # ... and a sample is centred within this many radii (at least one voxel)
# An object whose smoothed length is below this many times its largest width is flagged
# ``short_object``: about as wide as it is long, so its length is nearer a diameter (within
# 10 % on every test capsule and blob, 5 % above the threshold) and its tortuosity is 1.
SHORT_OBJECT_ASPECT = 1.5
# End caps (see ``cap_ends``). The last ``END_TRIM_FACTOR`` radii of path at a skeleton end are
# not trusted; the object's axis is taken from two cross-sections, there and
# ``END_DIRECTION_NM`` (at least one radius) further in, and the end is carried along it to
# the surface. 2 radii were chosen on 840 capsules (1.5 leaves part of the detour along Z) and
# checked on 480 others; see "Ends, by orientation" in docs/engineering/stitching.md.
END_TRIM_FACTOR = 2.0
END_DIRECTION_NM = 100.0
END_SHARE_ONE = 0.8         # of a branch that ends at a branch point: the most its end may replace
END_SECTION_FACTOR = 1.35   # a cross-section is the object within this many radii of the path
END_STEP_FACTOR = 1 / 3     # the centreline is followed in steps of this many radii (at least one voxel)
END_TIP_SHARE = 0.5         # following stops where the cross-section falls under this share of the widest
END_AXIS_ROUNDS = 3         # times the two cross-sections are re-cut square to the axis they give
RAY_STEP_NM = 1.0
ROUTE_STEP_NM = 10.0
ROUTE_WINDOWS_NM = (200.0, 120.0, 60.0, 30.0, 15.0)     # smoothing of a line led round a gap: the first inside
CLOSED_NM = 1e-6            # ends of a line this close are one point: a closed ring
# ``length_method``: how ``length_smoothed_um`` was measured (see ``correct_line``).
METHOD_SKELETON, METHOD_CENTRE_CURVE, METHOD_WAVEFRONT = "skeleton", "centre_curve", "wavefront"
# When the wavefront line replaces the one made from the skeleton (see ``correct_line``).
WAVEFRONT_TOLERANCE = 0.05  # the two lengths may differ by this share
LONGEST_FACTOR = 1.10       # a line longer than this many times the longest shortest path goes astray
SPUR_FACTOR = 3.0           # a side branch under this many radii (1.5 widths) can be a spur
TIP_MISSED_FACTOR = 1.5     # a far end of the object is missed when the line stays this many radii away
# Identifies how the numbers were made; written to measure_run.json, the logs and the delivery
# README. Raise the number whenever a definition or a parameter changes.
METHOD_VERSION = (f"morphology/9 (length: TEASAR cable of the largest 26-connected piece, objects on an array face skeletonised inside a "
                  f"{BORDER_PAD}-voxel margin; smoothed length: branch moving average "
                  f"{SMOOTH_WINDOW_NM:g} nm x {SMOOTH_PASSES}, ends carried to the surface along the local axis "
                  f"from {END_TRIM_FACTOR:g} radii in by following cross-section centres round bends, not at data "
                  f"edges, short unbranched objects along their centre curve, closed rings once round, kept inside the "
                  f"object, replaced by the line through shells of equal distance from the object's two far ends "
                  f"when an unbranched one is over {WAVEFRONT_TOLERANCE:.0%} longer than that or misses an end; "
                  f"tortuosity: smoothed longest path / end-to-end; "
                  f"width: largest inscribed sphere along the smoothed, end-capped centreline, tips (sphere x "
                  f"{END_CAP_FACTOR:g} reaches the end) left out, moved to the largest inscribed diameter when the "
                  f"rest is shorter than its radius; "
                  f"surface: marching cubes, isotropic sigma {SURFACE_SIGMA_NM:g} nm, cut at the voxel volume, "
                  f"sphericity from the same surface's volume; widths, counts and surface of the largest piece; "
                  f"fragmented: {FRAGMENTED_SHARE:.0%} of the voxels or more outside it; "
                  f"short_object: smoothed length < {SHORT_OBJECT_ASPECT:g} x largest width)")
_HALF_STEPS = np.array(list(itertools.product((0.0, -0.5, 0.5), repeat=3)))


@dataclass(frozen=True)
class Morphology:
    """Features of one object. ``None`` means not available: no skeleton (an
    object below the dust size) or no measurable value."""
    length_nm: float = 0.0
    length_smoothed_nm: float = 0.0
    width_mean_nm: float | None = None
    width_median_nm: float | None = None
    width_min_nm: float | None = None
    width_max_nm: float | None = None
    branch_points: int | None = None
    endpoints: int | None = None
    longest_path_nm: float | None = None
    longest_path_smoothed_nm: float | None = None
    end_to_end_nm: float | None = None
    tortuosity: float | None = None
    surface_area_nm2: float | None = None
    sphericity: float | None = None
    # The volume enclosed by the surface whose area is ``surface_area_nm2`` (``surface_mesh``), the
    # one ``sphericity`` is computed from. Not the voxel-count volume, which is the object's volume.
    surface_volume_nm3: float | None = None
    length_method: str | None = None        # METHOD_*; None without a skeleton
    # Everything above is of the largest connected piece. These two say what that leaves out.
    pieces: int = 0                         # connected pieces (voxels sharing a face, edge or corner)
    outside_largest_frac: float = 0.0       # share of the object's voxels outside the largest piece

    @property
    def short_object(self) -> bool | None:
        """True when the object is too short for its width for the length to be reliable;
        ``None`` without a skeleton width."""
        if self.width_max_nm is None:
            return None
        return self.length_smoothed_nm < SHORT_OBJECT_ASPECT * self.width_max_nm

    @property
    def fragmented(self) -> bool:
        return self.outside_largest_frac >= FRAGMENTED_SHARE

    def row(self) -> dict[str, str]:
        """The ``MORPHOLOGY_FIELDS`` columns (empty where not available)."""
        def text(value, scale=1.0):
            return "" if value is None else repr(value / scale) if isinstance(value, float) else str(value)

        return {
            "width_mean_nm": text(self.width_mean_nm), "width_median_nm": text(self.width_median_nm),
            "width_min_nm": text(self.width_min_nm), "width_max_nm": text(self.width_max_nm),
            "branch_points": text(self.branch_points), "endpoints": text(self.endpoints),
            "longest_path_um": text(self.longest_path_nm, 1e3), "end_to_end_um": text(self.end_to_end_nm, 1e3),
            "tortuosity": text(self.tortuosity), "surface_area_um2": text(self.surface_area_nm2, 1e6),
            "sphericity": text(self.sphericity), "length_smoothed_um": text(self.length_smoothed_nm, 1e3),
            "longest_path_smoothed_um": text(self.longest_path_smoothed_nm, 1e3),
            "short_object": "" if self.short_object is None else "true" if self.short_object else "false",
            "length_method": self.length_method or "",
            "surface_volume_um3": text(self.surface_volume_nm3, 1e9),
            "n_pieces": str(self.pieces), "outside_largest_frac": repr(float(self.outside_largest_frac)),
            "fragmented": "true" if self.fragmented else "false",
        }


EMPTY_ROW = dict.fromkeys(MORPHOLOGY_FIELDS, "")


# --- width -------------------------------------------------------------------

def background_shell_nm(mask: np.ndarray, voxel) -> np.ndarray:
    """Centres (nm, array coordinates) of the background voxels that share a
    face with the object, including the layer just outside the array. The
    nearest background voxel to any point inside the object is one of them."""
    padded = np.pad(mask, 1)
    shell = np.zeros(padded.shape, bool)
    for axis in range(3):
        lower = [slice(None)] * 3
        upper = [slice(None)] * 3
        lower[axis], upper[axis] = slice(None, -1), slice(1, None)
        shell[tuple(lower)] |= padded[tuple(upper)]
        shell[tuple(upper)] |= padded[tuple(lower)]
    shell &= ~padded
    return (np.argwhere(shell) - 1) * np.asarray(voxel, float)


def skeleton_radii_nm(mask: np.ndarray, vertices_nm: np.ndarray, voxel, *, refine: bool = True) -> np.ndarray:
    """Inscribed-sphere radius (nm) at each skeleton vertex: the distance to
    the nearest background voxel centre, voxel size applied.

    With ``refine=False`` this is exactly the anisotropic Euclidean distance
    transform of the mask sampled at the vertices. With ``refine`` the radius
    is the largest over the vertex and its half-voxel shifts, because a
    skeleton voxel can be half a voxel off the true centreline (always, when
    the object is an even number of voxels across), which would read up to
    half a voxel (15 nm in Z at 30 nm) too small."""
    tree = cKDTree(background_shell_nm(mask, voxel))
    points = np.asarray(vertices_nm, float)
    if not refine:
        return tree.query(points)[0]
    shifted = points[:, None, :] + _HALF_STEPS[None, :, :] * np.asarray(voxel, float)
    return tree.query(shifted.reshape(-1, 3))[0].reshape(len(points), -1).max(axis=1)


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    order = np.argsort(values, kind="stable")
    cumulative = np.cumsum(weights[order])
    return float(values[order][np.searchsorted(cumulative, cumulative[-1] / 2.0)])


def _refine_path(vertices_nm: np.ndarray, edges: np.ndarray, step_nm: float) -> tuple[np.ndarray, np.ndarray]:
    """The same graph with every edge cut into pieces of at most ``step_nm``. The original
    vertices keep their indices; the new ones follow."""
    lengths = np.linalg.norm(vertices_nm[edges[:, 0]] - vertices_nm[edges[:, 1]], axis=1)
    points, pieces, n = [vertices_nm], [], len(vertices_nm)
    for (a, b), length in zip(edges.tolist(), lengths):
        inner = max(int(math.ceil(length / step_nm)) - 1, 0)
        share = (np.arange(inner) + 1)[:, None] / (inner + 1)
        points.append(vertices_nm[a] + share * (vertices_nm[b] - vertices_nm[a]))
        chain = [a, *range(n, n + inner), b]
        pieces += zip(chain[:-1], chain[1:])
        n += inner
    return np.vstack(points), np.array(pieces, np.int64).reshape(-1, 2)


def _neighbours(n_vertices: int, edges: np.ndarray) -> list[list[int]]:
    neighbours: list[list[int]] = [[] for _ in range(n_vertices)]
    for a, b in edges.tolist():
        neighbours[a].append(b)
        neighbours[b].append(a)
    return neighbours


def _centred_radii(tree: cKDTree, points: np.ndarray, across: tuple[np.ndarray, np.ndarray], voxel: np.ndarray,
                   limits: np.ndarray, reach: np.ndarray) -> np.ndarray:
    """Radius of the largest inscribed sphere centred on the object's centreline beside each
    point: the point is moved square to the path (``across``: two unit vectors per point, zero
    where the path has no single direction) to where the distance to the background is largest,
    at most ``reach`` nm. The path itself can be part of a voxel off the centreline, and more
    where it crosses a neck between two blobs that are not in line. Never along the path: that
    would walk out of a neck. Stops at ``limits``, the largest inscribed radius of the piece."""
    turns = np.arange(8) * (math.pi / 4)
    best, centres = tree.query(points)[0], points.copy()
    step = float(voxel.max()) / 2
    while step >= float(voxel.min()) / 4:
        active = np.flatnonzero((best < limits) & (np.abs(across[0]).sum(axis=1) > 0))
        for _ in range(4):
            if not len(active):
                break
            ring = (np.cos(turns)[:, None, None] * across[0][active]
                    + np.sin(turns)[:, None, None] * across[1][active])
            tried = centres[active] + step * ring
            radii = tree.query(tried.reshape(-1, 3))[0].reshape(len(turns), -1)
            radii[np.linalg.norm(tried - points[active], axis=2) > reach[active]] = -1.0
            pick = radii.argmax(axis=0)
            found = radii[pick, np.arange(len(active))]
            better = found > best[active] + 1e-9
            moved = active[better]
            centres[moved], best[moved] = tried[pick[better], better], found[better]
            active = moved[best[moved] < limits[moved]]
        step /= 2
    return np.minimum(best, limits)


def centreline_widths_nm(mask: np.ndarray, voxel, centreline_nm: np.ndarray, edges: np.ndarray,
                         radii: np.ndarray) -> tuple[float, float, float, float]:
    """``(mean, median, min, max)`` width (nm) of the object along its centreline.

    ``centreline_nm`` is the smoothed skeleton with its ends carried to the tips (``cap_ends``),
    ``edges`` its edges and ``radii`` the inscribed radii at the raw skeleton's vertices
    (``skeleton_radii_nm``), whose largest is the largest inscribed sphere. The raw skeleton
    itself is not used for the other three: near its ends it leaves the axis and runs beside
    the surface, and in a short object that is most of it.

    The centreline is sampled every ``WIDTH_STEP_FACTOR`` radii (at least the smallest voxel
    size), each sample centred across the path (``_centred_radii``), and the samples are
    reduced by ``width_stats_nm``. What this measures on branches, rings, sheets, several pieces
    and cut-off ends is in docs/engineering/stitching.md ("Morphology")."""
    voxel = np.asarray(voxel, float)
    edges = unique_edges(edges)
    pieces = _pieces(len(centreline_nm), edges)
    largest = np.zeros(pieces.max() + 1)
    np.maximum.at(largest, pieces, radii)
    points, fine = _refine_path(np.asarray(centreline_nm, float), edges,
                                max(float(voxel.min()), WIDTH_STEP_FACTOR * float(radii.max())))
    limits = largest[_pieces(len(points), fine)]    # pieces are numbered by their first vertex: same numbers
    along = np.zeros_like(points)
    for vertex, near in enumerate(_neighbours(len(points), fine)):
        if len(near) == 1:
            along[vertex] = points[near[0]] - points[vertex]
        elif len(near) == 2:
            along[vertex] = points[near[1]] - points[near[0]]
    along /= np.maximum(np.linalg.norm(along, axis=1), 1e-12)[:, None]
    side = np.cross(along, np.eye(3)[np.argmin(np.abs(along), axis=1)])
    side /= np.maximum(np.linalg.norm(side, axis=1), 1e-12)[:, None]
    reach = np.maximum(float(voxel.max()), WIDTH_REACH_FACTOR * limits)
    fine_radii = _centred_radii(cKDTree(background_shell_nm(mask, voxel)), points, (side, np.cross(along, side)),
                                voxel, limits, reach)
    return width_stats_nm(fine_radii, points, fine, largest=limits)


def _pieces(n_vertices: int, edges: np.ndarray) -> np.ndarray:
    """The number of the connected piece each vertex belongs to."""
    graph = coo_matrix((np.ones(len(edges)), (edges[:, 0], edges[:, 1])), shape=(n_vertices, n_vertices))
    return connected_components(graph, directed=False)[1]


def _tips(radii: np.ndarray, vertices_nm: np.ndarray, edges: np.ndarray, largest: np.ndarray) -> np.ndarray:
    """Which vertices lie in a tip. A point belongs to the tip at a centreline end when its
    inscribed sphere, enlarged ``END_CAP_FACTOR`` times, reaches that end (measured along the
    path), and so does everything between it and the end. There the sphere is limited by the
    object's end, not by its sides: in a rounded tip its radius is the distance to the tip.

    What lies between counts whatever its own radius is. Judged alone, a point deep in a tip
    but close to the surface has a small sphere that reaches nothing, and would pass for body.
    ``largest`` (per vertex) is the largest inscribed radius of the piece: no sphere reaches
    farther, so the walk from each end stops there."""
    neighbours = _neighbours(len(vertices_nm), edges)
    tips = np.zeros(len(vertices_nm), bool)
    for end, near in enumerate(neighbours):
        if len(near) != 1:
            continue
        came_from, stack = {end: end}, [(end, 0.0)]
        while stack:
            vertex, distance = stack.pop()
            if distance >= END_CAP_FACTOR * largest[end]:
                continue
            if distance < END_CAP_FACTOR * radii[vertex]:
                back = vertex
                while not tips[back]:
                    tips[back] = True
                    back = came_from[back]
            for other in neighbours[vertex]:
                if other not in came_from:
                    came_from[other] = vertex
                    stack.append((other, distance + math.dist(vertices_nm[vertex], vertices_nm[other])))
    return tips


def width_stats_nm(radii: np.ndarray, vertices_nm: np.ndarray, edges: np.ndarray,
                   *, largest: np.ndarray | None = None) -> tuple[float, float, float, float]:
    """``(mean, median, min, max)`` width (2 x radius) along a centreline.

    The **body** is the centreline without its tips (``_tips``). Mean and median are weighted
    by the path each vertex stands for (half of each edge at it), so they do not depend on how
    densely the path is sampled. The minimum is the thinnest place of the body.

    An object with little or no body (a sphere has none) has one meaningful width, that of the
    largest sphere that fits inside. The change to it is gradual: with a body shorter than the
    largest radius ``R``, every body width is moved toward ``2 R`` by the missing share
    ``1 - body / R``. So nothing jumps where the body vanishes, and all three equal ``2 R``
    without one.

    Each connected piece is treated this way by itself, with its own ``R``, and counts with its
    body length, at least ``R``. ``largest`` is ``R`` per vertex; by default the largest of
    ``radii`` on the vertex's piece. The maximum is over the whole object."""
    edges = unique_edges(edges)
    pieces = _pieces(len(vertices_nm), edges)
    if largest is None:
        largest = np.zeros(pieces.max() + 1)
        np.maximum.at(largest, pieces, radii)
        largest = largest[pieces]
    weights = np.zeros(len(vertices_nm))
    lengths = np.linalg.norm(vertices_nm[edges[:, 0]] - vertices_nm[edges[:, 1]], axis=1)
    np.add.at(weights, edges[:, 0], lengths / 2)
    np.add.at(weights, edges[:, 1], lengths / 2)
    weights[_tips(radii, vertices_nm, edges, largest)] = 0.0
    all_widths, all_weights = [], []
    for piece in range(pieces.max() + 1):
        members = pieces == piece
        biggest = float(largest[members][0])
        body = np.flatnonzero(members & (weights > 0))
        length = float(weights[body].sum())
        if not len(body):
            all_widths.append(np.array([2.0 * biggest]))
            all_weights.append(np.array([biggest]))
            continue
        share = min(1.0, length / biggest)
        # The minimum only removes rounding: no radius is above the largest.
        all_widths.append(2.0 * np.minimum(share * radii[body] + (1.0 - share) * biggest, biggest))
        all_weights.append(weights[body] * max(1.0, biggest / length))
    widths, weights = np.concatenate(all_widths), np.concatenate(all_weights)
    low, high = float(widths.min()), float(2.0 * largest.max())
    mean = min(max(float(np.average(widths, weights=weights)), low), high)      # rounding only
    return mean, _weighted_median(widths, weights), low, high


# --- skeleton graph ----------------------------------------------------------

def longest_path(vertices_nm: np.ndarray, edges: np.ndarray) -> list[int]:
    """Vertex indices, in order, of the longest shortest path in the skeleton.
    Each connected piece is a tree, so its longest path is found by two sweeps
    (farthest vertex from any vertex, then farthest from that one); the longest
    over all pieces is returned. Empty when there is no edge."""
    n = len(vertices_nm)
    if n < 2 or not len(edges):
        return []
    lengths = np.linalg.norm(vertices_nm[edges[:, 0]] - vertices_nm[edges[:, 1]], axis=1)
    graph = coo_matrix((lengths, (edges[:, 0], edges[:, 1])), shape=(n, n)).tocsr()
    _, component = connected_components(graph, directed=False)
    starts = np.unique(component, return_index=True)[1]
    best, best_length = [], -1.0
    for row in np.atleast_2d(dijkstra(graph, directed=False, indices=starts)):
        first = int(np.argmax(np.where(np.isfinite(row), row, -1.0)))
        sweep, before = dijkstra(graph, directed=False, indices=first, return_predecessors=True)
        last = int(np.argmax(np.where(np.isfinite(sweep), sweep, -1.0)))
        if sweep[last] > best_length:
            best_length, best = float(sweep[last]), [last]
            while best[-1] != first:
                best.append(int(before[best[-1]]))
    return best[::-1]


def longest_path_nm(vertices_nm: np.ndarray, edges: np.ndarray) -> tuple[float, float]:
    """``(path length, end-to-end distance)`` of ``longest_path``, both in nm."""
    path = longest_path(vertices_nm, edges)
    if not path:
        return 0.0, 0.0
    return path_length_nm(vertices_nm[path]), float(np.linalg.norm(vertices_nm[path[0]] - vertices_nm[path[-1]]))


# --- smoothed length ---------------------------------------------------------

def unique_edges(edges: np.ndarray) -> np.ndarray:
    """``edges`` with each undirected edge once and self-loops removed."""
    edges = np.sort(np.asarray(edges, np.int64).reshape(-1, 2), axis=1)
    return np.unique(edges[edges[:, 0] != edges[:, 1]], axis=0).reshape(-1, 2)


def cable_nm(vertices_nm: np.ndarray, edges: np.ndarray) -> float:
    """Sum of edge lengths (nm), each undirected edge once."""
    edges = unique_edges(edges)
    return float(np.linalg.norm(vertices_nm[edges[:, 0]] - vertices_nm[edges[:, 1]], axis=1).sum())


def skeleton_branches(n_vertices: int, edges: np.ndarray) -> list[list[int]]:
    """The skeleton as ordered vertex paths. Each path runs between two nodes
    (vertices of degree other than 2: endpoints and branch points) through
    degree-2 vertices only; every edge is in exactly one path (repeated edges and self-loops are
    ignored). A closed loop
    without a node is one path that starts and ends at the same vertex."""
    neighbours: list[list[int]] = [[] for _ in range(n_vertices)]
    # A repeated edge would make a vertex look like part of a chain and the walk below
    # bounce between its two ends for ever, so each undirected edge is taken once.
    for a, b in unique_edges(edges).tolist():
        neighbours[a].append(b)
        neighbours[b].append(a)
    used: set[tuple[int, int]] = set()

    def walk(start: int, nxt: int) -> list[int]:
        path = [start, nxt]
        used.update(((start, nxt), (nxt, start)))
        while len(neighbours[path[-1]]) == 2 and path[-1] != start:
            a, b = neighbours[path[-1]]
            step = b if a == path[-2] else a
            used.update(((path[-1], step), (step, path[-1])))
            path.append(step)
        return path

    paths = []
    for node in range(n_vertices):
        if len(neighbours[node]) != 2:
            paths += [walk(node, nxt) for nxt in neighbours[node] if (node, nxt) not in used]
    for vertex in range(n_vertices):        # what is left are loops of degree-2 vertices
        paths += [walk(vertex, nxt) for nxt in neighbours[vertex] if (vertex, nxt) not in used]
    return paths


def smooth_skeleton(vertices_nm: np.ndarray, edges: np.ndarray, *, window_nm: float = SMOOTH_WINDOW_NM,
                    passes: int = SMOOTH_PASSES) -> np.ndarray:
    """The skeleton's vertices after smoothing each branch along its path.

    A TEASAR skeleton is a chain of voxel centres. Its raw length is too long
    wherever the true centreline is not a row of voxels: it hops between two
    equally central rows (30 nm per hop in Z), and it climbs oblique or curved
    stretches in voxel steps. On (30, 8, 8) nm voxels that reads 6-40 % long
    on test tubes, and 170 % on a cylinder centred between two Z planes.

    Each branch is smoothed with ``smooth_path`` ``passes`` times; endpoints
    and branch points stay where they are, so the topology and the ends are
    unchanged (the edges still apply). Bends tighter than about 2.5 tube radii
    are cut slightly (2-6 % short)."""
    vertices = np.asarray(vertices_nm, float)
    smoothed = vertices.copy()
    for path in skeleton_branches(len(vertices), np.asarray(edges, np.int64).reshape(-1, 2)):
        points = vertices[path]
        for _ in range(passes):
            points = smooth_path(points, window_nm)
        smoothed[path[1:-1]] = points[1:-1]
    return smoothed


def smoothed_cable_length_nm(vertices_nm: np.ndarray, edges: np.ndarray, *, window_nm: float = SMOOTH_WINDOW_NM,
                             passes: int = SMOOTH_PASSES) -> float:
    """Cable length (nm) of the skeleton after ``smooth_skeleton``."""
    return cable_nm(smooth_skeleton(vertices_nm, edges, window_nm=window_nm, passes=passes), edges)


# --- end caps ----------------------------------------------------------------

def _surface_along(mask: np.ndarray, voxel: np.ndarray, start: np.ndarray, direction: np.ndarray,
                   reach_nm: float, stop_at_gaps: bool = False) -> tuple[float, tuple[int, ...]] | None:
    """Distance (nm) from ``start`` along ``direction`` to where the ray leaves the object for
    the last time within ``reach_nm``, and the last voxel inside. ``None`` when ``start`` is
    outside or the ray is still inside at ``reach_nm``. A voxel owns the box around its centre,
    so the surface is a voxel face. The last exit, not the first: a dent in a rough surface
    can lie on the line before the tip does (on the real tile the first exit halved a few
    small objects). With ``stop_at_gaps`` it is the first exit after all: past a gap the ray is
    in another part of the object, and the line would cross the background."""
    along = np.arange(0.0, reach_nm + RAY_STEP_NM, RAY_STEP_NM)
    index = np.rint((start + along[:, None] * direction) / voxel).astype(np.int64)
    in_array = ((index >= 0) & (index < mask.shape)).all(axis=1)
    within = np.zeros(len(along), bool)
    within[in_array] = mask[tuple(index[in_array].T)]
    if not within[0] or (within.all() if stop_at_gaps else within[-1]):
        return None
    last_in = int(np.argmin(within)) - 1 if stop_at_gaps else len(within) - 1 - int(np.argmax(within[::-1]))
    return float(along[last_in] + RAY_STEP_NM / 2), tuple(int(i) for i in index[last_in])


def _tip_along(mask: np.ndarray, voxel: np.ndarray, start: np.ndarray, direction: np.ndarray,
               reach_nm: float, stop_at_gaps: bool = False) -> tuple[float, tuple[int, ...]] | None:
    """``_surface_along``, with the distance averaged over a small bundle of parallel rays.

    One ray leaves the object at a voxel face, so its distance moves in steps of up to a voxel
    as the object shifts on the grid. Eight more rays a third of the largest voxel size to the
    sides cross other voxels and step at other places; their mean is smoother (not along Z,
    where every ray meets the same planes). On a rounded tip they stop about a nanometre
    earlier than the central one. The last voxel inside is the central ray's."""
    centre = _surface_along(mask, voxel, start, direction, reach_nm, stop_at_gaps)
    if centre is None:
        return None
    side = np.cross(direction, np.eye(3)[int(np.argmin(np.abs(direction)))])
    side /= np.linalg.norm(side)
    other = np.cross(direction, side)
    spread = float(voxel.max()) / 3
    distances = [centre[0]]
    for i, j in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
        hit = _surface_along(mask, voxel, start + spread * (i * side + j * other), direction, reach_nm,
                             stop_at_gaps)
        if hit is not None:
            distances.append(hit[0])
    return float(np.mean(distances)), centre[1]


def _voxels_near(mask: np.ndarray, voxel: np.ndarray, centre: np.ndarray, radius_nm: float) -> np.ndarray:
    """Positions (nm, relative to ``centre``) of the object's voxels within ``radius_nm``."""
    low = np.maximum(np.floor((centre - radius_nm) / voxel).astype(int), 0)
    high = np.minimum(np.ceil((centre + radius_nm) / voxel).astype(int) + 1, mask.shape)
    if (high <= low).any():
        return np.zeros((0, 3))
    offsets = (np.argwhere(mask[tuple(slice(i, j) for i, j in zip(low, high))]) + low) * voxel - centre
    return offsets[np.einsum("ij,ij->i", offsets, offsets) <= radius_nm ** 2]


def _recentre(mask: np.ndarray, voxel: np.ndarray, point: np.ndarray, normal: np.ndarray,
              radius_nm: float) -> np.ndarray:
    """``point`` moved to the centroid of the object's cross-section through it: the voxels
    within ``END_SECTION_FACTOR`` radii of it in a slab one voxel thick across ``normal``. A
    skeleton point can sit a good part of a radius off the axis near an end; the centroid of
    a (possibly slanted) cut through a tube is on the axis."""
    return _section(mask, voxel, point, normal, radius_nm)[0]


def _section(mask: np.ndarray, voxel: np.ndarray, point: np.ndarray, normal: np.ndarray,
             radius_nm: float) -> tuple[np.ndarray, int]:
    """Centroid and voxel count of the cross-section through ``point`` (see ``_recentre``)."""
    near = _voxels_near(mask, voxel, point, END_SECTION_FACTOR * radius_nm)
    near = near[np.abs(near @ normal) <= float(voxel.max()) / 2]
    return (point + near.mean(axis=0) if len(near) else point), len(near)


def _follow(mask: np.ndarray, voxel: np.ndarray, start: np.ndarray, direction: np.ndarray, radius_nm: float,
            reach_nm: float, stop_at_gaps: bool = False) -> tuple[list[np.ndarray], tuple[int, ...]] | None:
    """The object's centreline from ``start`` to its surface, following bends: a list of points
    ending at the tip, and the last voxel inside. Each step goes ``END_STEP`` along the current
    direction, moves onto the centroid of the cross-section there (``_recentre``), and turns
    the direction toward the step just made. When the next step would leave the object, the
    tip is where the last direction leaves it (``_tip_along``). ``None`` when no tip is found
    within ``reach_nm`` of path."""
    step = max(float(voxel.max()), END_STEP_FACTOR * radius_nm)
    points, centre, tangent, travelled = [], np.asarray(start, float), np.asarray(direction, float), 0.0
    widest = _section(mask, voxel, centre, tangent, radius_nm)[1]
    while travelled < reach_nm:
        ahead = centre + step * tangent
        index = np.rint(ahead / voxel).astype(np.int64)
        if ((index < 0) | (index >= mask.shape)).any() or not mask[tuple(index)]:
            break
        section, count = _section(mask, voxel, ahead, tangent, radius_nm)
        widest = max(widest, count)
        if count < END_TIP_SHARE * widest:
            break       # inside the rounded tip: a few voxels' centroid is noise, the ray is not
        moved = section - centre
        length = float(np.linalg.norm(moved))
        if length < step / 4 or moved @ tangent <= 0:
            break
        centre = centre + moved
        tangent = tangent + moved / length
        tangent /= np.linalg.norm(tangent)
        points.append(centre)
        travelled += length
    hit = _tip_along(mask, voxel, centre, tangent, step + 2 * radius_nm + 3 * float(voxel.max()), stop_at_gaps)
    if hit is None:
        return None
    return [*points, centre + hit[0] * tangent], hit[1]


def _in_boxes(index, boxes) -> bool:
    return any(all(box[2 * a] <= index[a] < box[2 * a + 1] for a in range(3)) for box in boxes)


def _principal_axis(mask: np.ndarray, voxel: np.ndarray):
    """``(centroid, unit axis)`` of the object's voxels: the axis of largest spread."""
    points = np.argwhere(mask) * voxel
    centroid = points.mean(axis=0)
    _, vectors = np.linalg.eigh(np.cov((points - centroid).T))
    return centroid, vectors[:, -1]


def _centre_curve(mask: np.ndarray, voxel: np.ndarray, toward: np.ndarray, radius_nm: float, reach_nm: float,
                  stop_at_gaps: bool = False):
    """``(curve, the last voxel inside at each end)``: the object's centreline followed both ways from
    the cross-section through its centroid, cut across its principal axis; from the side away
    from ``toward`` to the other. ``(None, ())`` when it does not reach the surface."""
    centroid, axis = _principal_axis(mask, voxel)
    if axis @ toward < 0:
        axis = -axis
    middle = centroid
    for _ in range(END_AXIS_ROUNDS):
        middle = _recentre(mask, voxel, middle, axis, radius_nm)
    sides = [_follow(mask, voxel, middle, sign * axis, radius_nm, reach_nm, stop_at_gaps) for sign in (-1.0, 1.0)]
    if None in sides:
        return None, ()
    return np.array([*sides[0][0][::-1], middle, *sides[1][0]]), (sides[0][1], sides[1][1])


def cap_ends(mask: np.ndarray, voxel, vertices_nm: np.ndarray, edges: np.ndarray, radii: np.ndarray,
             *, cut_boxes=(), stop_at_gaps: bool = False, placed: list | None = None) -> tuple[np.ndarray, bool]:
    """``vertices_nm`` (a smoothed skeleton) with every skeleton end moved to the object's tip,
    and whether the object was measured along its centre curve instead (below).

    A TEASAR skeleton does not end at the tip of a rounded end: it bends away from the axis
    inside the cap and stops at the surface beside the tip (68 nm off the axis and 24 nm short
    of the tip on a 120 nm capsule along X; along Z it leaves the axis earlier and can stop a
    whole radius short). The bend adds about as much path as the early stop removes, so the
    length is roughly right by accident for most orientations, but not along Z, and the
    end-to-end distance is always short.

    For each end, two cross-sections of the object are cut (``_recentre``): one
    ``END_TRIM_FACTOR`` radii of path from the end, one ``END_DIRECTION_NM`` (at least one
    radius) further in. The line through their centroids gives a point on the axis and a
    direction. From the inner one the object's centreline is followed to the surface
    (``_follow``), round any bend, and replaces the path from there to the end, its vertices
    spread along it, so the edges still apply.

    **Centre curve.** The object is measured along a curve followed both ways from the
    cross-section through its centroid, cut across its principal axis, when all of this
    holds: its skeleton is one unbranched path with two ends; after setting aside
    ``END_TRIM_FACTOR`` radii of path at each end (the radius being the largest inscribed
    radius on that end's stretch, as ``trim`` finds it), less than ``END_DIRECTION_NM`` or
    the path's largest radius, whichever is larger, is left between the two; the curve
    reaches the surface both ways; and neither end is cut off (below). In round numbers: an
    unbranched object whose smoothed skeleton is shorter than 2.5 times its largest width
    (4 radii + 100 nm when the radius is under 100 nm). The second return value says so.

    An end is left exactly as it was when its last ray leaves the object inside one of
    ``cut_boxes`` ((z0, z1, y0, y1, x0, x1) in mask voxels: the voxel layers where the data
    stops), or when the end itself is in one: the object is cut off there and has no tip.
    It is also left alone when no axis can be found (a branch of two or three points).

    ``stop_at_gaps`` ends every last ray at the first voxel outside. ``placed``, when given, gets
    ``(vertices from the end inward, radius)`` for each end that was carried."""
    voxel = np.asarray(voxel, float)
    vertices = np.asarray(vertices_nm, float)
    capped = vertices.copy()
    centre_curve = False
    edges = unique_edges(edges)
    degree = np.bincount(edges.ravel(), minlength=len(vertices))
    slack = 3 * float(voxel.max())

    def cut_off(end_point, last_inside) -> bool:
        end_voxel = tuple(int(i) for i in np.rint(end_point / voxel))
        return bool(cut_boxes) and (_in_boxes(last_inside, cut_boxes) or _in_boxes(end_voxel, cut_boxes))

    def trim(along, order, allowed):
        """``(cut, back, radius)``: where the replaced stretch starts, where the direction is
        taken from, and the object's radius there. The radius is the largest on the path out
        to ``back``: a skeleton end that sits beside the tip, or at the rim of a flat end, has
        small radii of its own for a long way in, and they say nothing about the width."""
        radius = float(radii[order[0]])
        while True:
            far_enough = np.flatnonzero(along[:allowed + 1] >= END_TRIM_FACTOR * radius)
            cut = int(far_enough[0]) if len(far_enough) else allowed
            back = min(int(np.searchsorted(along, along[cut] + max(END_DIRECTION_NM, radius), "left")),
                       len(order) - 1)
            widest = float(radii[order[:back + 1]].max())
            if widest <= radius:
                return cut, back, radius
            radius = widest

    branches = skeleton_branches(len(vertices), edges)
    for path in branches:
        if path[0] == path[-1]:
            continue
        ends = [degree[path[0]] == 1, degree[path[-1]] == 1]
        points = vertices[path]
        steps = np.linalg.norm(np.diff(points, axis=0), axis=1)
        total = float(steps.sum())
        if all(ends):
            forward = np.concatenate([[0.0], np.cumsum(steps)])
            first = trim(forward, path, len(path) - 1)[0]
            second = trim(total - forward[::-1], path[::-1], len(path) - 1)[0]
            middle = forward[len(path) - 1 - second] - forward[first]
            if middle < max(END_DIRECTION_NM, radii[path].max()):
                # Short rod: its centre curve, followed both ways from the middle cross-section.
                if len(branches) != 1:
                    continue
                widest = float(radii[path].max())
                curve, last_inside = _centre_curve(mask, voxel, points[-1] - points[0], widest,
                                                   total + 2 * widest + slack, stop_at_gaps)
                if curve is None or cut_off(points[0], last_inside[0]) or cut_off(points[-1], last_inside[1]):
                    continue
                capped[path] = _spread(curve, np.linspace(0.0, 1.0, len(path)))
                centre_curve = True
                continue
        for is_end, order in zip(ends, (path, path[::-1])):
            if not is_end:
                continue
            pts = vertices[order]
            along = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))])
            allowed = len(order) - 1 if all(ends) else int(np.searchsorted(along, END_SHARE_ONE * total, "right")) - 1
            cut, back, radius = trim(along, order, allowed)
            if cut < 1 or back <= cut:
                continue
            rough = pts[cut] - pts[back]
            rough /= max(float(np.linalg.norm(rough)), 1e-12)
            # Each round moves the two points onto the axis and squares the cuts to it; a point
            # that starts far off the axis needs more than one. A branch point is not on the
            # branch's own axis, so it is used as it is.
            anchor, behind, direction = pts[cut], pts[back], rough
            for _ in range(END_AXIS_ROUNDS):
                anchor = _recentre(mask, voxel, anchor, direction, radius)
                if degree[order[back]] < 3:
                    behind = _recentre(mask, voxel, behind, direction, radius)
                norm = float(np.linalg.norm(anchor - behind))
                if norm <= 0:
                    break
                direction = (anchor - behind) / norm
            if norm <= 0:
                continue
            # From the inner cross-section the object's own centreline is followed to the tip.
            # The path's last stretch is replaced by it, vertices spread along it. It starts at
            # the path's own point, not at the centroid beside it: a skeleton keeps to voxel
            # centres, up to half a voxel off the axis, and a step sideways there would add
            # length.
            followed = _follow(mask, voxel, behind, direction, radius, along[back] + radius + slack,
                               stop_at_gaps)
            if followed is None or cut_off(pts[0], followed[1]):
                continue
            curve = np.array([*followed[0][::-1], pts[back]])
            capped[order[:back + 1]] = _spread(curve, along[:back + 1] / along[back])
            if placed is not None:
                placed.append((order[:back + 1], radius))
    return capped, centre_curve


# --- replacing a line that goes astray ----------------------------------------

def largest_piece(mask: np.ndarray) -> tuple[np.ndarray, int, int]:
    """``(largest connected piece, number of pieces, voxels outside it)`` of a mask. Voxels that
    share a face, edge or corner are connected, as for the skeleton. ``mask`` itself is returned
    when it is one piece."""
    labels, count = ndi.label(mask, CONNECTED)
    if count < 2:
        return mask, count, 0
    sizes = np.bincount(labels.ravel())
    sizes[0] = 0
    biggest = int(sizes.argmax())
    return labels == biggest, count, int(sizes.sum() - sizes[biggest])


def _outside(mask: np.ndarray, voxel: np.ndarray, points: np.ndarray, edges: np.ndarray) -> bool:
    """Whether more than the smallest voxel size of a line lies outside the object. Less than that
    is rounding: a tip is the mean of nine rays."""
    return length_outside_nm(mask, voxel, points[edges[:, 0]], points[edges[:, 1]]) > float(voxel.min())


def _nudged_inside(mask: np.ndarray, voxel: np.ndarray, line: np.ndarray) -> np.ndarray:
    """``line`` with every point that is outside the object moved to the nearest place inside it, when
    that is at most the largest voxel size away: a dent in a rough surface, or a tight bend cut
    by smoothing. A point farther out is in a real gap and stays, so the caller still sees it."""
    out = np.flatnonzero(~inside(mask, voxel, line))
    if not len(out):
        return line
    line, reach = line.copy(), float(voxel.max())
    for vertex in out:
        near = _voxels_near(mask, voxel, line[vertex], reach + float(np.linalg.norm(voxel)) / 2)
        if len(near):
            # The nearest point of each voxel's box, a hair inside it.
            step = near - np.clip(near, -0.499 * voxel, 0.499 * voxel)
            distance = np.linalg.norm(step, axis=1)
            if distance.min() <= reach:
                line[vertex] = line[vertex] + step[np.argmin(distance)]
    return line


def _routed_inside(mask: np.ndarray, voxel: np.ndarray, line: np.ndarray) -> np.ndarray:
    """An ordered ``line`` with every stretch outside the object replaced by the shortest way round
    inside it, lightly smoothed. Points just outside are nudged in first."""
    points = _nudged_inside(mask, voxel, resample(line, ROUTE_STEP_NM))
    fine = _refine_path(points, _chain(len(points)), ROUTE_STEP_NM / 4)[0] if len(points) > 1 else points
    if inside(mask, voxel, fine).all():
        return points
    fine = resample(points, ROUTE_STEP_NM / 4)
    good = np.flatnonzero(inside(mask, voxel, fine))
    if len(good) < 2:
        return points
    pieces = [fine[good[0]][None]]
    for a, b in zip(good[:-1], good[1:]):
        if b > a + 1:
            ends = [nearest_voxel(mask, voxel, fine[i]) for i in (a, b)]
            if ends[0] != ends[1]:
                way = dijkstra3d.binary_dijkstra(np.asfortranarray(mask), *ends, anisotropy=tuple(voxel))
                pieces.append(np.asarray(way, float) * voxel)
        pieces.append(fine[b][None])
    way = resample(np.vstack(pieces), ROUTE_STEP_NM / 4)
    for window in ROUTE_WINDOWS_NM:
        routed = _nudged_inside(mask, voxel, smooth_path(way, window))
        if not _outside(mask, voxel, routed, _chain(len(routed))):
            break
    return routed


def _branches_routed(mask: np.ndarray, voxel: np.ndarray, line: np.ndarray,
                     edges: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """``(line, edges)`` (branched) with every branch that leaves the object led round inside it
    (``_routed_inside``). Its two ends stay, so the branch points do; it gets new vertices between them."""
    points, new_edges, count = [line], [], len(line)
    for path in skeleton_branches(len(line), edges):
        if not _outside(mask, voxel, line[path], _chain(len(path))):
            new_edges.append(np.stack([path[:-1], path[1:]], axis=1))
            continue
        between = _routed_inside(mask, voxel, line[path])[1:-1]
        chain = [path[0], *range(count, count + len(between)), path[-1]]
        points.append(between)
        count += len(between)
        new_edges.append(np.stack([chain[:-1], chain[1:]], axis=1))
    joined, new_edges = np.vstack(points), unique_edges(np.vstack(new_edges))
    used, renumbered = np.unique(new_edges, return_inverse=True)     # the replaced vertices go
    return joined[used], renumbered.reshape(new_edges.shape)


def _tip_missed(mask: np.ndarray, voxel: np.ndarray, line: np.ndarray, between: Span, radius_nm: float) -> bool:
    """Whether the line stays far from one of the object's two farthest places. The far *ends* are
    what counts, not any far voxel: that can be in a side lobe, which the line rightly passes."""
    near = line_voxels(mask, voxel, line)
    if not near:
        return True
    distance = distance_inside(mask, voxel, near)
    return max(float(distance[end]) for end in between.ends) > TIP_MISSED_FACTOR * radius_nm


def _own_ends(mask: np.ndarray, voxel: np.ndarray, vertices: np.ndarray, line: np.ndarray, placed) -> np.ndarray:
    """``line`` (a branched object's, ends carried) with every carried end that leaves its own part
    of the object drawn again inside it. An end's part is the voxels whose nearest raw skeleton
    vertex, measured inside the object, is one the end replaces. Parts do not overlap, so no
    two ends, and no end and a branch, cover the same stretch."""
    sources = [tuple(int(i) for i in v) for v in np.rint(vertices / voxel).astype(int)]
    _, nearest = dijkstra3d.euclidean_distance_field(np.asfortranarray(mask), sources, anisotropy=tuple(voxel),
                                                     return_feature_map=True)
    line = line.copy()
    owner = np.full(len(vertices) + 1, -1)
    for number, (order, _) in enumerate(placed):
        owner[np.asarray(order[:-1]) + 1] = number
    part_of = np.where(mask, owner[nearest], -1)
    for number, (order, radius) in enumerate(placed):
        part = part_of == number
        start = line[order[-1]]
        curve = line[order]
        own = ndi.binary_dilation(part, CONNECTED) & mask
        redrawn = end_line(part | _voxel_at(mask, voxel, start), voxel, start, vertices[order[0]], radius)
        if redrawn is None:
            continue
        astray = length_outside_nm(own, voxel, curve[:-1], curve[1:]) > radius
        if astray or path_length_nm(curve) > (1 + WAVEFRONT_TOLERANCE) * path_length_nm(redrawn) + radius:
            steps = np.linalg.norm(np.diff(vertices[order], axis=0), axis=1)
            along = np.concatenate([[0.0], np.cumsum(steps)])
            line[order] = _spread(redrawn[::-1], along / along[-1])
    return line


def _voxel_at(mask: np.ndarray, voxel: np.ndarray, point: np.ndarray) -> np.ndarray:
    out = np.zeros(mask.shape, bool)
    out[nearest_voxel(mask, voxel, point)] = True
    return out


def _spurs_only(vertices: np.ndarray, edges: np.ndarray, degree: np.ndarray, main: list[int],
                radius_nm: float) -> bool:
    """Whether every branch off the main path is short: under ``SPUR_FACTOR`` largest radii."""
    on_main = set(zip(main[:-1], main[1:])) | set(zip(main[1:], main[:-1]))
    return all(path_length_nm(vertices[path]) < SPUR_FACTOR * radius_nm
               for path in skeleton_branches(len(vertices), edges) if (path[0], path[1]) not in on_main)


def correct_line(mask: np.ndarray, voxel, vertices: np.ndarray, edges: np.ndarray, radii: np.ndarray,
                 smoothed: np.ndarray, *, cut_boxes=()) -> tuple[np.ndarray, np.ndarray, str]:
    """``(points, edges, length method)`` of the line a one-piece object is measured on.

    The smoothed skeleton with its ends carried to the tips (``cap_ends``) is the line, unless:

    - *Closed ring.* It is measured once round (``wavefront.ring_line``).
    - *Outside the object.* Points just outside (a dent, a tight bend) are moved in
      (``_nudged_inside``). A longer stretch goes round the gap inside the object
      (``_routed_inside``), on an unbranched line only if that adds at most ``WAVEFRONT_TOLERANCE``.
    - *Unbranched and astray*, judged by the wavefront line (``wavefront_line``), which replaces
      it: a skeleton line more than ``WAVEFRONT_TOLERANCE`` longer; or as much shorter *and*
      missing a far end of the object (``_tip_missed``); or one that could not be brought inside.
      A centre curve is right on short objects and is replaced only when it left the object or is
      longer than ``LONGEST_FACTOR`` times the longest shortest path inside it. The wavefront
      line must stay inside; must not be longer than that either, unless it is shorter than the
      line it replaces; and must not exceed the shortest path itself when it is the longer of the
      two, because there it is usually a side lobe that lengthens it. A skeleton whose only
      branches are spurs (``_spurs_only``) counts as unbranched when its main path is too long.
    - *Branched*, with an end that runs into another part of the object (``_own_ends``).

    A line that leaves the object and cannot be replaced ends at the first gap."""
    voxel = np.asarray(voxel, float)
    edges = unique_edges(edges)
    radius = float(radii.max())
    placed: list = []
    line, centre_curve = cap_ends(mask, voxel, smoothed, edges, radii, cut_boxes=cut_boxes, placed=placed)
    method = METHOD_CENTRE_CURVE if centre_curve else METHOD_SKELETON
    if not len(edges):
        return line, edges, method
    between = None
    if mask_topology(mask).holes > 0:
        between = span(mask, voxel)
        ring = ring_line(mask, voxel, between, radius)
        if ring is not None:
            ring = _routed_inside(mask, voxel, ring)
            return ring, _chain(len(ring)), METHOD_WAVEFRONT

    left = _outside(mask, voxel, line, edges)
    if left:
        line = _nudged_inside(mask, voxel, line)
        left = _outside(mask, voxel, line, edges)
    main = longest_path(line, edges)
    degree = np.bincount(edges.ravel(), minlength=len(line))
    branched = bool((degree > 2).any())
    path, line_edges = line[main], edges
    if left and not branched:
        routed = _routed_inside(mask, voxel, path)
        if (path_length_nm(routed) <= (1 + WAVEFRONT_TOLERANCE) * path_length_nm(path)
                and not _outside(mask, voxel, routed, _chain(len(routed)))):
            line, line_edges, path, left = routed, _chain(len(routed)), routed, False

    if not branched or _spurs_only(vertices, edges, degree, main, radius):
        between = between or span(mask, voxel)
        length, longest = path_length_nm(path), LONGEST_FACTOR * between.distance_nm
        if centre_curve and not left and length <= longest:
            return line, line_edges, method
        other = _routed_inside(mask, voxel, wavefront_line(mask, voxel, between, radius, longest))
        new = path_length_nm(other)
        too_long = length > (1 + WAVEFRONT_TOLERANCE) * new
        # The path is between voxel centres, a line between surfaces: half a voxel more at each end.
        too_short = (not cut_boxes and not branched and length < (1 - WAVEFRONT_TOLERANCE) * new
                     and new <= between.distance_nm + float(np.linalg.norm(voxel))
                     and _tip_missed(mask, voxel, path, between, radius))
        if (left and not branched and new <= longest) or too_long or too_short:
            if not _outside(mask, voxel, other, _chain(len(other))):
                return other, _chain(len(other)), METHOD_WAVEFRONT
        if left and not branched:
            routed = _routed_inside(mask, voxel, path)
            if path_length_nm(routed) <= longest and not _outside(mask, voxel, routed, _chain(len(routed))):
                return routed, _chain(len(routed)), method
    if not branched:
        if left:
            line = _nudged_inside(mask, voxel, cap_ends(mask, voxel, smoothed, edges, radii, cut_boxes=cut_boxes,
                                                        stop_at_gaps=True)[0])
        return line, line_edges, method
    for stop_at_gaps in (False, True):
        if stop_at_gaps:
            placed = []
            line = cap_ends(mask, voxel, smoothed, edges, radii, cut_boxes=cut_boxes, stop_at_gaps=True,
                            placed=placed)[0]
        if placed:
            line = _own_ends(mask, voxel, vertices, line, placed)
        line, line_edges = _nudged_inside(mask, voxel, line), edges
        if _outside(mask, voxel, line, line_edges):
            line, line_edges = _branches_routed(mask, voxel, line, line_edges)
        if not _outside(mask, voxel, line, line_edges):
            break
    return line, line_edges, method


def _chain(count: int) -> np.ndarray:
    return np.stack([np.arange(count - 1), np.arange(1, count)], axis=1)


# --- topology ----------------------------------------------------------------

@dataclass(frozen=True)
class Topology:
    """Shape facts of a mask that do not depend on its skeleton."""
    euler_number: int           # pieces - holes + cavities
    piece_voxels: list[int]     # voxels of each disconnected piece, largest first
    cavities: int               # enclosed background pockets

    @property
    def holes(self) -> int:
        """Through-holes: 1 for a ring, 0 for a hook however nearly closed."""
        return len(self.piece_voxels) + self.cavities - self.euler_number


def mask_topology(mask: np.ndarray) -> Topology:
    """Pieces, cavities and Euler number of a (Z, Y, X) mask. Voxels that share a face, edge or
    corner are connected, as they are for the skeleton (kimimaro), so background is connected
    through faces only. Every through-hole counts, down to one voxel wide."""
    from skimage.measure import euler_number

    solid = np.pad(np.asarray(mask) > 0, 1)
    pieces, count = ndi.label(solid, np.ones((3, 3, 3), bool))
    _, outside = ndi.label(~solid)
    sizes = sorted(np.bincount(pieces.ravel(), minlength=count + 1)[1:].tolist(), reverse=True)
    return Topology(int(euler_number(solid, connectivity=3)), sizes, max(0, outside - 1))


# --- surface -----------------------------------------------------------------

def surface_mesh(mask: np.ndarray, voxel, *, sigma_nm: float = SURFACE_SIGMA_NM) -> tuple[float, float] | None:
    """``(area nm^2, enclosed volume nm^3)`` of the object's surface; ``None`` for an empty mask.

    The mask is smoothed with a Gaussian of ``sigma_nm`` in physical units, so the smoothing
    has the same width along Z as along X and Y however anisotropic the voxels are. The
    surface is then cut at the level that leaves exactly as many voxels inside as the mask
    has, not at 0.5: a 0.5 cut moves a curved surface inward by about sigma^2 / radius, which
    shrank small objects (an object 3 voxels thick in Z lost half its area). So the surface
    encloses the object's voxel volume, and its area is measured on a shape of the right size.

    The volume is the one enclosed by this same mesh (divergence theorem), so area and volume
    describe one closed surface and ``sphericity`` cannot exceed 1. It is close to, but not
    exactly, the voxel count times the voxel volume. ``sigma_nm=0`` meshes the raw voxels."""
    from skimage.measure import marching_cubes, mesh_surface_area

    if not mask.any():
        return None
    voxel = np.asarray(voxel, float)
    sigma = sigma_nm / voxel
    box = ndi.find_objects(mask.astype(np.uint8))[0]
    pad = [(p, p) for p in (np.ceil(4 * sigma).astype(int) + 2)]
    solid = np.pad(mask[box], pad).astype(np.float32)
    count = int(np.count_nonzero(solid))
    if sigma_nm > 0:
        field = ndi.gaussian_filter(solid, sigma)
        # The count-th and (count+1)-th largest values; the cut lies between them.
        ranked = -np.partition(-field.ravel(), (count - 1, count))
        level = float((ranked[count - 1] + ranked[count]) / 2)
    else:
        field, level = solid, 0.5
    vertices, faces, _, _ = marching_cubes(field, level, spacing=tuple(float(v) for v in voxel))
    corners = vertices[faces]
    enclosed = abs(float(np.einsum("ij,ij->i", corners[:, 0], np.cross(corners[:, 1], corners[:, 2])).sum())) / 6.0
    return float(mesh_surface_area(vertices, faces)), enclosed


def surface_area_nm2(mask: np.ndarray, voxel, *, sigma_nm: float = SURFACE_SIGMA_NM) -> float | None:
    """Area (nm^2) of the object's surface (see ``surface_mesh``). ``None`` for an empty mask."""
    mesh = surface_mesh(mask, voxel, sigma_nm=sigma_nm)
    return None if mesh is None else mesh[0]


def sphericity(volume_nm3: float, area_nm2: float) -> float:
    """Wadell sphericity: the surface of a sphere of the same volume over the
    object's surface. 1 for a sphere, lower for anything else. Pass the volume
    enclosed by the surface whose area is given (``surface_mesh``): a volume from
    another shape (the blocky voxel count against a smoothed surface) can read
    above 1."""
    return math.pi ** (1 / 3) * (6.0 * volume_nm3) ** (2 / 3) / area_nm2


# --- entry point -------------------------------------------------------------

@dataclass(frozen=True)
class LengthTrace:
    """The lines one object's lengths are measured on, in nm, (Z, Y, X). ``vertices`` and ``smoothed``
    are the raw skeleton before and after ``smooth_skeleton``, with ``edges``. ``final`` has edges of
    its own: a wavefront line does not follow the skeleton."""
    vertices: np.ndarray        # the raw TEASAR skeleton
    edges: np.ndarray
    radii: np.ndarray           # inscribed radius (nm) at each raw vertex
    smoothed: np.ndarray        # after ``smooth_skeleton``
    final: np.ndarray           # after ``correct_line``: ``length_smoothed_nm`` is ``cable_nm(final, final_edges)``
    final_edges: np.ndarray
    method: str                 # how ``final`` was made: ``length_method``
    main: list[int]             # ``longest_path`` of ``final``
    length_nm: float            # raw cable length

    @property
    def moved(self) -> np.ndarray:
        """For each vertex of ``final``, whether it was placed (True) or is where smoothing left it."""
        if len(self.final) != len(self.smoothed) or self.method == METHOD_WAVEFRONT:
            return np.ones(len(self.final), bool)
        return (self.final != self.smoothed).any(axis=1)

    @property
    def raw_main(self) -> list[int]:
        """The main path on the raw skeleton: the same vertices, or its own longest path when the
        final line does not follow the skeleton."""
        follows = len(self.final) == len(self.vertices) and self.method != METHOD_WAVEFRONT
        return self.main if follows else longest_path(self.vertices, self.edges)


def trace_length(mask: np.ndarray, voxel, *, dust_size: int = DUST_SIZE, cut_boxes=(),
                 teasar_const_nm: float = TEASAR_CONST_NM) -> LengthTrace | None:
    """The skeleton of the largest connected piece of ``mask`` and the corrected line
    ``measure_morphology`` measures; ``None`` when that piece has no skeleton (empty, or below the
    dust size)."""
    mask = largest_piece(np.asarray(mask) > 0)[0]
    skeleton = skeletonize_mask(mask, voxel, dust_size=dust_size, teasar_const_nm=teasar_const_nm)
    if skeleton is None or not len(skeleton.vertices):
        return None
    vertices = np.asarray(skeleton.vertices, float)        # nm, (Z, Y, X)
    edges = np.asarray(skeleton.edges, np.int64).reshape(-1, 2)
    radii = skeleton_radii_nm(mask, vertices, voxel)
    smoothed = smooth_skeleton(vertices, edges)
    # One main path, chosen on the corrected line and measured both ways.
    final, final_edges, method = correct_line(mask, voxel, vertices, edges, radii, smoothed, cut_boxes=cut_boxes)
    return LengthTrace(vertices, edges, radii, smoothed, final, final_edges, method,
                       longest_path(final, final_edges),
                       float(cable_length(skeleton.vertices, skeleton.edges, [1, 1, 1])))


def measure_morphology(mask: np.ndarray, voxel_size_zyx, *, dust_size: int = DUST_SIZE,
                       cut_boxes=(), teasar_const_nm: float = TEASAR_CONST_NM) -> Morphology:
    """Cable length and morphology of the largest connected piece of a binary (Z, Y, X) mask, and how
    much of the mask is not in it (``pieces``, ``outside_largest_frac``).

    ``length_nm`` is exactly ``measurements.skeleton_length_nm`` of that piece
    (same skeleton). Voxel size is passed once: the skeleton's vertices
    are already in nm."""
    voxel = validate_voxel_size(voxel_size_zyx)
    mask = np.asarray(mask) > 0
    count = int(np.count_nonzero(mask))
    if not count:
        return Morphology()
    mask, pieces, outside = largest_piece(mask)
    area, enclosed = surface_mesh(mask, voxel)
    shape = {"surface_area_nm2": area, "surface_volume_nm3": enclosed,
             "sphericity": sphericity(enclosed, area) if area else None,
             "pieces": pieces, "outside_largest_frac": outside / count}
    trace = trace_length(mask, voxel, dust_size=dust_size, cut_boxes=cut_boxes, teasar_const_nm=teasar_const_nm)
    if trace is None:
        return Morphology(**shape)

    line, edges, main = trace.final, trace.final_edges, trace.main
    degree = np.bincount(edges.ravel(), minlength=len(line))
    # Widths need a centreline that stays on the axis up to its ends. An end cut off at the data
    # edge is left where the skeleton has it for the length, but not here.
    centreline, centre_edges = (line, edges) if not cut_boxes else correct_line(
        mask, voxel, trace.vertices, trace.edges, trace.radii, trace.smoothed)[:2]
    radii = trace.radii if len(centreline) == len(trace.radii) else np.full(len(centreline), trace.radii.max())
    mean, median, low, _ = centreline_widths_nm(mask, voxel, centreline, centre_edges, radii)
    end_to_end = float(np.linalg.norm(line[main[0]] - line[main[-1]])) if main else 0.0
    main_length, raw_main = path_length_nm(line[main]), path_length_nm(trace.vertices[trace.raw_main])
    apart = end_to_end > CLOSED_NM        # a closed ring has a main path but no two ends
    return Morphology(
        length_nm=trace.length_nm,
        length_smoothed_nm=cable_nm(line, edges),
        width_mean_nm=mean, width_median_nm=median, width_min_nm=low, width_max_nm=2.0 * float(trace.radii.max()),
        branch_points=int(np.count_nonzero(degree >= 3)), endpoints=int(np.count_nonzero(degree == 1)),
        longest_path_nm=raw_main if main_length > 0 else None,
        longest_path_smoothed_nm=main_length if main_length > 0 else None,
        end_to_end_nm=end_to_end if apart else None,
        tortuosity=main_length / end_to_end if apart else None,
        length_method=trace.method, **shape)
