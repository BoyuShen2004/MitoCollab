"""A centreline drawn from distances measured inside the object, without its skeleton.

``morphology.correct_line`` uses it where the line made from the TEASAR skeleton is wrong. That
line's ends are followed step by step from cross-sections no wider than 1.35 inscribed radii; in
a wide or flat body such a cut never reaches the sides, nothing pulls the line to the middle and
it can curl back through the same body.

Here every voxel gets its distance, inside the object, from the two voxels farthest apart. Voxels
at the same place between those two form a shell, and the line runs through the shells' centres.
It advances from one end to the other by construction, so it cannot turn back, and a mirrored
object gives the mirrored line. Its weakness is a side lobe: a shell that reaches into one has its
centre pulled toward it, so the line reads long there. See docs/engineering/stitching.md.

Points are nm, (Z, Y, X), voxel ``i`` centred at ``i * voxel``. Voxels that share a face, edge or
corner are connected, as for the skeleton.
"""

from __future__ import annotations

from dataclasses import dataclass

import dijkstra3d
import numpy as np
import scipy.ndimage as ndi

CONNECTED = np.ones((3, 3, 3), bool)
SHELL_FACTOR = 1 / 3        # shells are this many inscribed radii thick (at least the largest voxel size)
SMOOTHING = ((100.0, 1), (200.0, 1), (200.0, 2))    # window (nm), passes; see ``wavefront_line``
TIP_CUT_FACTOR = 1.0        # the last radii of the line are replaced by a straight run to the surface ...
TIP_BACK_FACTOR = 1.0       # ... in the direction of the radii before them
TIP_RUN_SHARE = 0.9         # a run shorter than this share of what it replaces has missed the tip
LOOP_SHARE = 0.3            # a loop over at least this share of the object makes it a closed ring
SAMPLE_NM = 2.0


# --- polylines ---------------------------------------------------------------

def path_length_nm(points: np.ndarray) -> float:
    return float(np.linalg.norm(np.diff(points, axis=0), axis=1).sum()) if len(points) > 1 else 0.0


def smooth_path(points: np.ndarray, window_nm: float) -> np.ndarray:
    """``points`` (an ordered path, nm) with every point replaced by the mean
    of the path within ``window_nm / 2`` of it along the path, weighted by the
    cable each point stands for. The window shrinks toward the two ends, so
    the first and last point do not move."""
    if len(points) < 3:
        return points
    steps = np.linalg.norm(np.diff(points, axis=0), axis=1)
    along = np.concatenate([[0.0], np.cumsum(steps)])
    weights = np.zeros(len(points))
    weights[:-1] += steps / 2
    weights[1:] += steps / 2
    total_weight = np.concatenate([[0.0], np.cumsum(weights)])
    total_points = np.vstack([np.zeros(3), np.cumsum(points * weights[:, None], axis=0)])
    half = np.minimum(window_nm / 2, np.minimum(along, along[-1] - along))
    first = np.searchsorted(along, along - half, "left")
    last = np.searchsorted(along, along + half, "right")
    smoothed = (total_points[last] - total_points[first]) / np.maximum(total_weight[last] - total_weight[first],
                                                                       1e-12)[:, None]
    smoothed[0], smoothed[-1] = points[0], points[-1]
    return smoothed


def spread(polyline: np.ndarray, fractions: np.ndarray) -> np.ndarray:
    """Points at the given fractions (0 = first point, 1 = last) of a polyline's length."""
    steps = np.linalg.norm(np.diff(polyline, axis=0), axis=1)
    along = np.concatenate([[0.0], np.cumsum(steps)])
    targets = np.clip(fractions, 0.0, 1.0) * along[-1]
    return np.stack([np.interp(targets, along, polyline[:, a]) for a in range(3)], axis=1)


def resample(polyline: np.ndarray, step_nm: float) -> np.ndarray:
    return spread(polyline, np.linspace(0.0, 1.0, max(int(path_length_nm(polyline) / step_nm), 2) + 1))


# --- positions in a mask -----------------------------------------------------

def inside(mask: np.ndarray, voxel: np.ndarray, points: np.ndarray) -> np.ndarray:
    """Whether each point lies in a voxel of the object."""
    index = np.rint(np.asarray(points) / voxel).astype(np.int64)
    in_array = ((index >= 0) & (index < mask.shape)).all(axis=1)
    out = np.zeros(len(index), bool)
    out[in_array] = mask[tuple(index[in_array].T)]
    return out


def length_outside_nm(mask: np.ndarray, voxel: np.ndarray, starts: np.ndarray, ends: np.ndarray) -> float:
    """How much (nm) of the straight segments ``starts`` to ``ends`` lies outside the object."""
    lengths = np.linalg.norm(ends - starts, axis=1)
    pieces = np.maximum(np.ceil(lengths / SAMPLE_NM).astype(int), 1)
    segment = np.repeat(np.arange(len(lengths)), pieces)
    first = np.concatenate([[0], np.cumsum(pieces)[:-1]])
    share = (np.arange(len(segment)) - first[segment] + 0.5) / pieces[segment]
    points = starts[segment] + share[:, None] * (ends - starts)[segment]
    return float((~inside(mask, voxel, points) * (lengths / pieces)[segment]).sum())


def nearest_voxel(mask: np.ndarray, voxel: np.ndarray, point: np.ndarray) -> tuple[int, int, int]:
    index = np.clip(np.rint(np.asarray(point) / voxel).astype(int), 0, np.array(mask.shape) - 1)
    if not mask[tuple(index)]:
        members = np.argwhere(mask)
        index = members[np.argmin((((members * voxel) - point) ** 2).sum(axis=1))]
    return tuple(int(i) for i in index)


def distance_inside(mask: np.ndarray, voxel: np.ndarray, sources) -> np.ndarray:
    """Shortest distance (nm) inside the object from ``sources`` (one voxel or a list) through
    neighbouring voxel centres; infinite outside it."""
    return dijkstra3d.euclidean_distance_field(np.asfortranarray(mask), sources, anisotropy=tuple(voxel))


def line_voxels(mask: np.ndarray, voxel: np.ndarray, line: np.ndarray) -> list[tuple[int, int, int]]:
    """The object's voxels a line passes through."""
    points = resample(line, float(voxel.min()) / 2)
    points = points[inside(mask, voxel, points)]
    return [tuple(int(i) for i in v) for v in np.unique(np.rint(points / voxel).astype(int), axis=0)]


# --- shells ------------------------------------------------------------------

@dataclass(frozen=True)
class Span:
    """A one-piece mask between its two farthest voxels."""
    ends: tuple                 # the two voxels
    distance_nm: float          # between them, inside the object ("R" in the docs)
    position: np.ndarray        # per voxel (nm): 0 at one end, growing toward the other; infinite outside


def _farthest(mask: np.ndarray, distance: np.ndarray) -> tuple[int, int, int]:
    where = np.where(mask & np.isfinite(distance), distance, -1.0)
    return tuple(int(i) for i in np.unravel_index(int(np.argmax(where)), where.shape))


def span(mask: np.ndarray, voxel: np.ndarray) -> Span:
    """Sweeps from the voxel nearest the centroid (a start that mirrors with the object) to the
    farthest voxel, to the farthest from that, and once more. ``position`` is half the difference
    of the distances to the two ends, so neither end is special."""
    centre = nearest_voxel(mask, voxel, np.argwhere(mask).mean(axis=0) * voxel)
    first = _farthest(mask, distance_inside(mask, voxel, centre))
    from_first = distance_inside(mask, voxel, first)
    last = _farthest(mask, from_first)
    from_last = distance_inside(mask, voxel, last)
    other = _farthest(mask, from_last)
    if from_last[other] > from_first[last] + 1.0:
        first, from_first = other, distance_inside(mask, voxel, other)
    position = np.where(mask, (from_first - np.where(mask, from_last, 0.0)) / 2, np.inf)
    position -= position[mask].min()
    return Span((first, last), float(from_first[last]), position)


def _centre(mask: np.ndarray, voxel: np.ndarray, members: np.ndarray) -> np.ndarray:
    """Centroid of ``members`` (voxel indices); their voxel nearest to it when it is outside the object."""
    points = members * voxel
    centre = points.mean(axis=0)
    if not inside(mask, voxel, centre[None])[0]:
        centre = points[np.argmin(((points - centre) ** 2).sum(axis=1))]
    return centre


def _shells(mask: np.ndarray, position: np.ndarray, thickness_nm: float) -> list[np.ndarray]:
    """Voxel indices of each shell, in order of ``position``."""
    members = np.argwhere(mask & np.isfinite(position))
    at = position[tuple(members.T)]
    order = np.argsort(at, kind="stable")
    count = max(int(round(float(at.max()) / thickness_nm)), 1)
    bounds = np.searchsorted(at[order], np.arange(1, count) * (float(at.max()) / count), "left")
    return [shell for shell in np.split(members[order], bounds) if len(shell)]


def _split(shell: np.ndarray) -> tuple[np.ndarray, int]:
    """The connected piece (from 1) of each voxel of a shell, and how many there are."""
    low = shell.min(axis=0)
    box = np.zeros(shell.max(axis=0) - low + 1, bool)
    box[tuple((shell - low).T)] = True
    labels, count = ndi.label(box, CONNECTED)
    return labels[tuple((shell - low).T)], count


def _axis(mask: np.ndarray, voxel: np.ndarray, position: np.ndarray, start, end, thickness_nm: float) -> np.ndarray:
    """Centres of the shells from ``start`` to ``end``. Where a shell is in several pieces, the one
    on the shortest path between the two counts."""
    route = np.asarray(dijkstra3d.binary_dijkstra(np.asfortranarray(mask), start, end, anisotropy=tuple(voxel)),
                       dtype=np.int64)
    centres = []
    for shell in _shells(mask, position, thickness_nm):
        labels, count = _split(shell)
        if count > 1:
            middle = float(position[tuple(shell.T)].mean())
            seed = route[np.argmin(np.abs(position[tuple(route.T)] - middle))]
            labels_near = labels[np.argmin((((shell - seed) * voxel) ** 2).sum(axis=1))]
            shell = shell[labels == labels_near]
        centres.append(_centre(mask, voxel, shell))
    if len(centres) < 2:
        centres = [np.asarray(start) * voxel, np.asarray(end) * voxel]
    return np.array(centres)


def _to_surface(mask: np.ndarray, voxel: np.ndarray, line: np.ndarray, radius_nm: float) -> np.ndarray:
    """``line`` with its last ``TIP_CUT_FACTOR`` radii (at most 30 % of it) replaced by a straight run
    to where the object ends, in the direction of the stretch before them. The last shells are cut
    off obliquely by the surface, so their centres say little about where the tip is. The run
    stops at the first voxel outside. Where that is before the end of what it replaces (the object
    ends in a nub or turns there), less is replaced: half as much, then nothing."""
    back = line[::-1]
    along = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(back, axis=0), axis=1))])
    steps = np.arange(0.0, float(np.linalg.norm(np.array(mask.shape) * voxel)) + 2.0)
    for factor in (TIP_CUT_FACTOR, TIP_CUT_FACTOR / 2, 0.0):
        cut = int(np.searchsorted(along, min(factor * radius_nm, 0.3 * along[-1])))
        far = int(np.searchsorted(along, min((factor + TIP_BACK_FACTOR) * radius_nm, 0.6 * along[-1])))
        kept = back[cut:]
        direction = kept[0] - kept[:max(far - cut, 1) + 1].mean(axis=0)
        norm = float(np.linalg.norm(direction))
        if norm == 0:
            return line
        run = inside(mask, voxel, kept[0] + steps[:, None] * direction / norm)
        reach = max((len(run) if run.all() else int(np.argmin(run))) - 0.5, 0.0)
        if reach >= TIP_RUN_SHARE * along[cut]:
            break
    return np.vstack([kept[::-1], kept[0] + reach * direction / norm])


def wavefront_line(mask: np.ndarray, voxel: np.ndarray, between: Span, radius_nm: float,
                   longest_nm: float) -> np.ndarray:
    """The line from one end of a one-piece mask to the other. It is smoothed as lightly as
    possible (``SMOOTHING``): more only while it is longer than ``longest_nm``, which means that
    it still zigzags (round a small hole, or where a shell reaches into a lobe)."""
    axis = resample(_axis(mask, voxel, between.position, *between.ends, _thickness(voxel, radius_nm)), 10.0)
    line = axis
    for window, passes in SMOOTHING:
        line = axis
        for _ in range(passes):
            line = smooth_path(line, window)
        line = _to_surface(mask, voxel, _to_surface(mask, voxel, line, radius_nm)[::-1], radius_nm)[::-1]
        if path_length_nm(line) <= longest_nm:
            break
    return line


def _thickness(voxel: np.ndarray, radius_nm: float) -> float:
    return max(float(voxel.max()), SHELL_FACTOR * radius_nm)


def end_line(mask: np.ndarray, voxel: np.ndarray, start: np.ndarray, tip: np.ndarray,
             radius_nm: float) -> np.ndarray | None:
    """The line from ``start`` to the surface near ``tip`` (the skeleton's own end), in a mask that
    is one end of a branched object: through the shells of distance from ``start``, as far out
    as ``tip`` is. ``None`` when the two are not connected or the same voxel."""
    source, end = nearest_voxel(mask, voxel, start), nearest_voxel(mask, voxel, tip)
    position = distance_inside(mask, voxel, source)
    if end == source or not np.isfinite(position[end]):
        return None
    reached = mask & (position <= position[end])
    line = np.vstack([start, _axis(reached, voxel, position, source, end, _thickness(voxel, radius_nm))[1:]])
    window, passes = SMOOTHING[0]
    line = resample(line, 10.0)
    for _ in range(passes):
        line = smooth_path(line, window)
    return _to_surface(mask, voxel, line, radius_nm)


# --- closed rings ------------------------------------------------------------

def ring_line(mask: np.ndarray, voxel: np.ndarray, between: Span, radius_nm: float) -> np.ndarray | None:
    """A line once round a closed ring, or ``None`` when the object is not one.

    In a ring the shells between the two ends come in two pieces, one on each side. The object is
    a ring when that holds without a break over at least ``LOOP_SHARE`` of its shells; a small hole
    or a ragged side loop is not enough. The line goes up one side and down the other. With a tail, it starts at the tail's
    tip. With tails on both sides no single line covers everything once, and ``None`` is returned."""
    shells = _shells(mask, between.position, _thickness(voxel, radius_nm))
    pieces = []
    for shell in shells:
        labels, count = _split(shell)
        parts = sorted((shell[labels == i + 1] for i in range(count)), key=len, reverse=True)
        pieces.append(parts)
    # A side counts when it has at least a fifth of the other's voxels: crumbs of a shell do not.
    double = np.array([len(p) > 1 and len(p[1]) >= 0.2 * len(p[0]) for p in pieces])
    best, start = (0, 0), None
    for i, flag in enumerate([*double, False]):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            best, start = max(best, (i - start, -start)), None
    length, first = best[0], -best[1]
    last = first + length - 1
    if length < LOOP_SHARE * len(shells) or length < 2:
        return None
    before = [_centre(mask, voxel, p[0]) for p in pieces[:first]]
    after = [_centre(mask, voxel, p[0]) for p in pieces[last + 1:]]
    step = _thickness(voxel, radius_nm)
    tails = [len(side) * step > 4 * radius_nm for side in (before, after)]
    if all(tails) or not before or not after:
        return None
    sides = [[_centre(mask, voxel, pieces[first][k])] for k in (0, 1)]
    for parts in pieces[first + 1:last + 1]:
        centres = [_centre(mask, voxel, p) for p in parts[:2]]
        ends = [side[-1] for side in sides]
        straight = np.linalg.norm(centres[0] - ends[0]) + np.linalg.norm(centres[1] - ends[1])
        crossed = np.linalg.norm(centres[1] - ends[0]) + np.linalg.norm(centres[0] - ends[1])
        for side, centre in zip(sides, centres if straight <= crossed else centres[::-1]):
            side.append(centre)
    if tails[1]:
        before, after, sides = after[::-1], before[::-1], [side[::-1] for side in sides]
    # ``before`` now holds the tail, if any; the far end of the ring is one shell or a few.
    loop = np.array([before[-1], *sides[0], after[0], *sides[1][::-1], before[-1]])
    window, _ = SMOOTHING[0]
    fine = resample(loop, 10.0)
    if not any(tails):          # no beginning: smooth the seam like any other place
        around = np.vstack([fine[:-1], fine[:-1], fine])
        third = len(fine) - 1
        return smooth_path(around, window)[third:2 * third + 1]
    tail = _to_surface(mask, voxel, resample(np.array(before[::-1]), 10.0), radius_nm)[::-1] \
        if len(before) > 1 else np.array(before)
    return smooth_path(np.vstack([tail, fine[1:]]), window)
