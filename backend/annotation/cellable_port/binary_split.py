"""Two-instance proposals on the selected foreground, in physical ZYX coordinates."""
from collections import OrderedDict
from threading import Lock

import base64
import hashlib
import io

import numpy as np
from scipy import ndimage as ndi
from skimage.segmentation import watershed

from .labels_3d import _label_mesh

CONNECTED = np.ones((3, 3, 3), dtype=bool)


def _squared_distance(shape, point, spacing):
    z, y, x = np.ogrid[:shape[0], :shape[1], :shape[2]]
    axes = (z, y, x)
    return sum(((a.astype(np.float32) - p) * float(s)) ** 2
               for a, p, s in zip(axes, point, spacing))


def _interior_depth(mask, spacing):
    """Exact physical EDT, with only one XY plane of float64 scratch at a time."""
    nearest = ndi.distance_transform_edt(np.pad(mask, 1), sampling=spacing,
                                         return_distances=False, return_indices=True)
    nearest = nearest[:, 1:-1, 1:-1, 1:-1]
    nz, ny, nx = mask.shape
    ys, xs = np.ogrid[1:ny + 1, 1:nx + 1]
    depth = np.empty(mask.shape, dtype=np.float32)
    squared = np.empty((ny, nx), dtype=np.float64)
    delta = np.empty_like(squared)
    for z in range(nz):
        squared.fill(0)
        for axis, coord in enumerate((z + 1, ys, xs)):
            np.subtract(nearest[axis, z], coord, out=delta, dtype=np.float64)
            delta *= spacing[axis]
            np.square(delta, out=delta)
            squared += delta
        np.sqrt(squared, out=depth[z])
    return depth


def _neck_markers(depth, volume):
    """Find two substantial interiors separated by a shallow constriction.

    Inspect the physical distance field from low to high: the first separation
    represents a thinner connection than a later break within either lobe.
    """
    min_core = max(8, int(np.ceil(volume * 0.002)))
    for threshold in depth.max() * np.array([0.12, 0.18, 0.25, 0.33, 0.42, 0.52, 0.63, 0.75]):
        cores, count = ndi.label(depth > threshold, structure=CONNECTED)
        if count < 2:
            continue
        sizes = np.bincount(cores.ravel(), minlength=count + 1)
        sizes[0] = 0
        first = sizes.argmax()
        sizes[first] = 0
        second = sizes.argmax()
        if sizes[second] < min_core:
            continue
        markers = np.zeros(depth.shape, dtype=np.uint8)
        markers[cores == first] = 1
        markers[cores == second] = 2
        return markers
    return None


def _edge_candidate(image, mask, spacing, depth, markers):
    sigma = np.maximum(0.5, 1.2 / spacing)
    smooth = ndi.gaussian_filter(image.astype(np.float32), sigma)
    gradient = np.zeros(mask.shape, dtype=np.float32)
    for axis, size in enumerate(mask.shape):
        if size > 1:
            gradient += (np.gradient(smooth, axis=axis) / spacing[axis]) ** 2
    del smooth
    np.sqrt(gradient, out=gradient)
    scale = float(np.percentile(gradient[mask], 95))
    if scale > 0:
        gradient /= scale
        np.minimum(gradient, 2.0, out=gradient)
        gradient -= 0.35 * depth
        yield "EM edges", watershed(gradient, markers, mask=mask, connectivity=CONNECTED) == 2


def _grouped_candidates(mask, image, spacing, seeds, groups):
    """Grow the two user-named instances from all their native 3D markers."""
    markers = np.zeros(mask.shape, dtype=np.uint8)
    for point, group in zip(seeds, groups, strict=True):
        if any(p < 0 or p >= n for p, n in zip(point, mask.shape)) or not mask[point]:
            raise ValueError("Every A/B point must be inside the selected label.")
        marker = 1 if group == "A" else 2
        if markers[point] not in (0, marker):
            raise ValueError("The same voxel cannot belong to both A and B.")
        markers[point] = marker
    spacing = np.asarray(spacing, dtype=np.float32)
    spacing = spacing / spacing.min()
    depth = _interior_depth(mask, spacing)
    depth /= max(float(depth.max()), 1.e-8)
    # Components without a marker stay with the original (A) instance.
    child = watershed(-depth, markers, mask=mask, connectivity=CONNECTED) == 2
    yield "A/B shape", child
    for _, edge_child in _edge_candidate(image, mask, spacing, depth, markers):
        if not np.array_equal(child, edge_child):
            yield "A/B EM edges", edge_child


def binary_candidates(mask, image, spacing, seeds):
    """Yield distinct two-way partitions; every foreground voxel belongs to one child."""
    if seeds and (len(seeds) != 2 or seeds[0] == seeds[1] or
                  any(any(p < 0 or p >= n for p, n in zip(s, mask.shape)) or not mask[s] for s in seeds)):
        raise ValueError("Place two distinct seeds inside the target, one in each mitochondrion.")
    volume = int(mask.sum())
    # Require both 32 foreground voxels and 1% of the instance on each side.
    auto_min = max(32, (volume + 99) // 100)
    min_child = 1 if seeds else auto_min
    components, n = ndi.label(mask, structure=CONNECTED)
    if n == 2:
        second = components == 2
        second_size = int(second.sum())
        if seeds and components[seeds[0]] != components[seeds[1]]:
            yield "Disconnected pieces", second
            return
        if min(second_size, volume - second_size) >= auto_min:
            if seeds:
                raise ValueError("Both seeds are on the same disconnected piece.")
            yield "Disconnected pieces", second
            return
        # Split the main body. Its detached speck stays with the original ID.
        body_id = 1 if second_size <= volume - second_size else 2
        if seeds and components[seeds[0]] != body_id:
            raise ValueError("Place one seed in each intended piece of the main body.")
        mask = components == body_id
        del second
    elif n != 1:
        raise ValueError("Binary preview needs one connected object or two separate pieces. Inspect the connected components with Split.")
    del components
    total = int(mask.sum()) if n == 2 else volume
    if total < 2 * min_child:
        return
    spacing = np.asarray(spacing, dtype=np.float32)
    spacing = spacing / spacing.min()
    depth = _interior_depth(mask, spacing)
    neck = None if seeds else _neck_markers(depth, total)
    if not seeds:
        first = np.unravel_index(depth.argmax(), mask.shape)
        score = _squared_distance(mask.shape, first, spacing) * depth ** 2
        second = np.unravel_index(score.argmax(), mask.shape)
        del score
        seeds = [first, second]
    markers = np.zeros(mask.shape, dtype=np.uint8)
    separation = np.linalg.norm((np.asarray(seeds[0]) - seeds[1]) * spacing)
    for i, seed in enumerate(seeds, 1):
        radius = min(0.5 * depth[seed], separation / 3)
        near = mask & (_squared_distance(mask.shape, seed, spacing) <= radius ** 2)
        markers[seed] = i
        markers[ndi.binary_propagation(markers == i, mask=near, structure=CONNECTED)] = i
    del near
    depth /= max(float(depth.max()), 1.e-8)

    def proposals():
        if neck is not None:
            yield "Narrow neck", watershed(-depth, neck, mask=mask, connectivity=CONNECTED) == 2
        name = "Distant seeds" if neck is not None else "Narrow neck"
        yield name, watershed(-depth, markers, mask=mask, connectivity=CONNECTED) == 2
        # Use membrane contrast only within the parent mask. Cristae can also
        # produce strong edges, hence this is a separate candidate for review.
        yield from _edge_candidate(image, mask, spacing, depth, markers)
        # A physical bisector is an alternative for broad contact, even when
        # the segmentation has no constriction. Skip cuts that fragment a child.
        half = mask & (_squared_distance(mask.shape, seeds[1], spacing)
                       < _squared_distance(mask.shape, seeds[0], spacing))
        if all(ndi.label(part, structure=CONNECTED)[1] == 1 for part in (half, mask & ~half)):
            yield "Between seeds", half

    previous = []
    for name, child in proposals():
        size = int(child.sum())
        if min(size, total - size) < min_child:
            continue
        if n == 2 and size > total - size:
            child = mask & ~child
            size = total - size
        # Automatic marker pairs can number the same two children in reverse.
        duplicate = False
        for old, old_size in previous:
            changed = np.count_nonzero(child != old)
            tolerance = 0.01 * min(size, total - size, old_size, total - old_size)
            if min(changed, total - changed) <= tolerance:
                duplicate = True
                break
        if duplicate:
            continue
        previous.append((child, size))
        yield name, child


# Bound retained bit-packed results independently of the configured preview size.
_CACHE_BYTE_LIMIT = 32_000_000
_partitions = OrderedDict()
_partitions_lock = Lock()


def cached_binary_candidates(mask, image, spacing, seeds, groups=()):
    """Cache only complete runs. An abandoned preview cannot cache a partial list."""
    digest = hashlib.sha256()
    digest.update(np.ascontiguousarray(mask).view(np.uint8))
    digest.update(np.ascontiguousarray(image).view(np.uint8))
    key = (mask.shape, image.dtype.str, tuple(spacing), tuple(seeds), tuple(groups), digest.digest())
    with _partitions_lock:
        previous = _partitions.get(key)
        if previous is not None:
            _partitions.move_to_end(key)
    if previous is not None:
        for name, bits in previous:
            yield name, np.unpackbits(bits, count=mask.size).view(bool).reshape(mask.shape)
        return
    packed = []
    candidates = (_grouped_candidates(mask, image, spacing, seeds, groups) if groups
                  else binary_candidates(mask, image, spacing, seeds))
    for name, child in candidates:
        packed.append((name, np.packbits(child)))
        yield name, child
    with _partitions_lock:
        _partitions[key] = packed
        _partitions.move_to_end(key)
        while len(_partitions) > 8 or sum(
            bits.nbytes for entry in _partitions.values() for _, bits in entry
        ) > _CACHE_BYTE_LIMIT:
            _partitions.popitem(last=False)


def preview_frame(mask, bbox, spacing):
    """Identify the exact parent and coordinate system seen by the annotator."""
    digest = hashlib.sha256(np.asarray(bbox, dtype="<i8").tobytes())
    digest.update(np.asarray(spacing, dtype="<f8").tobytes())
    digest.update(np.packbits(mask).tobytes())
    return digest.hexdigest()


def manual_partition(mask, spacing, plane, frame):
    """Cut full-resolution voxel centers in the preview mesh's physical XYZ frame."""
    if not isinstance(plane, dict) or plane.get("frame") != frame:
        raise ValueError("The previewed label has changed. Reopen the split preview.")
    try:
        normal = np.asarray(plane["normal"], dtype=float)
        offset = float(plane["offset"])
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Invalid cutting plane.") from exc
    if normal.shape != (3,) or not np.isfinite(offset) or not np.isclose(np.linalg.norm(normal), 1):
        raise ValueError("Invalid cutting plane.")
    z, y, x = np.ogrid[:mask.shape[0], :mask.shape[1], :mask.shape[2]]
    sz, sy, sx = np.asarray(spacing) / min(spacing)
    child = mask & (x * (sx * normal[0]) + y * (sy * normal[1]) + z * (sz * normal[2]) > offset)
    size = int(child.sum())
    if not size or size == mask.sum():
        raise ValueError("The line missed the label. Draw across the connection.")
    if any(ndi.label(side, structure=CONNECTED)[1] != 1 for side in (child, mask & ~child)):
        raise ValueError("This plane leaves disconnected fragments on one or both sides. Use Outline fragment to split off just the piece you want.")
    return child


def _outline_projection(outline):
    if not isinstance(outline, dict):
        raise ValueError("Invalid 3D outline.")
    try:
        vertices = np.asarray(outline["polygon"], dtype=float)
        matrix = np.asarray(outline["projection"], dtype=float).reshape((4, 4), order="F")
    except (KeyError, ValueError, TypeError, OverflowError) as exc:
        raise ValueError("Invalid 3D selection.") from exc
    if (vertices.ndim != 2 or vertices.shape[1] != 2 or not 3 <= len(vertices) <= 128
            or not np.isfinite(matrix).all() or not np.isfinite(vertices).all()
            or np.abs(vertices).max() > 1.00001):
        raise ValueError("Draw a polygon with 3 to 128 points inside the view.")
    operation = outline.get("operation", "add")
    if operation not in ("add", "intersect"):
        raise ValueError("Unknown outline operation.")
    return operation, vertices, matrix, vertices.min(axis=0), vertices.max(axis=0)


def projected_fragment(mask, spacing, region, frame):
    """Apply camera-space outlines in drawing order to the native foreground voxels."""
    from skimage.measure import points_in_poly

    if not isinstance(region, dict) or region.get("frame") != frame:
        raise ValueError("The label changed. Reopen the fragment preview.")
    # A single polygon/projection is the original client format.
    outlines = region.get("outlines", [region])
    if not isinstance(outlines, list) or not 1 <= len(outlines) <= 64:
        raise ValueError("Use between 1 and 64 outlines per selection.")
    views = [_outline_projection(outline) for outline in outlines]
    if views[0][0] != "add":
        raise ValueError("Draw an initial outline before refining the selection.")
    result = np.zeros_like(mask)
    sz, sy, sx = np.asarray(spacing) / min(spacing)
    last_changed = False
    for z in range(mask.shape[0]):
        y, x = np.nonzero(mask[z])
        if not len(x):
            continue
        world = np.stack((x*sx, y*sy, np.full(len(x), z*sz), np.ones(len(x))))
        selected = np.zeros(len(x), dtype=bool)
        for index, (operation, vertices, matrix, lower, upper) in enumerate(views):
            clip = matrix @ world
            visible = (clip[3] > 0) & (np.abs(clip[2]) <= clip[3])
            visible &= selected if operation == "intersect" else ~selected
            view = (clip[:2] / np.where(visible, clip[3], 1)).T
            test = visible & ((view >= lower) & (view <= upper)).all(axis=1)
            matches = np.zeros_like(selected)
            if test.any():
                matches[test] = points_in_poly(view[test], vertices)
            if operation == "intersect":
                if index == len(views) - 1 and not np.array_equal(selected, matches):
                    last_changed = True
                selected = matches
            else:
                selected |= matches
                if index == len(views) - 1 and matches.any():
                    last_changed = True
        result[z, y[selected], x[selected]] = True
    if not result.any():
        if views[-1][0] == "intersect":
            raise ValueError("This outline misses the orange selection. Rotate the view and outline the part to keep.")
        raise ValueError("No voxels selected. Draw around the fragment.")
    if not last_changed:
        if views[-1][0] == "intersect":
            raise ValueError("This outline contains the entire selection. Draw more tightly or rotate to another angle.")
        raise ValueError("This outline adds no voxels to the selection.")
    if np.array_equal(result, mask):
        raise ValueError("The selection covers the whole instance. Draw around just the fragment.")
    return result


def partition_id(mask, child, bbox):
    digest = hashlib.sha256(np.asarray(bbox, dtype="<i8").tobytes())
    for data in (mask, child):
        digest.update(np.packbits(data).tobytes())
    return digest.hexdigest()


def preview_voxels(parts, spacing):
    """Four 2-bit instance assignments per byte, contiguous X then Y then Z."""
    values = parts.ravel()
    packed = values[::4].copy()
    for offset in (1, 2, 3):
        lane = values[offset::4]
        packed[:lane.size] |= lane << (offset * 2)
    return {"shape": list(parts.shape), "spacing": list(map(float, spacing)),
            "data": base64.b64encode(packed).decode("ascii")}


def preview_geometry(parts, spacing):
    bbox = tuple(v for size in parts.shape for v in (0, size))
    # Only the visualization is pooled. The pending edit uses the full mask.
    strides = tuple(max(1, int(np.ceil(n / 56))) for n in parts.shape)
    relative_spacing = np.asarray(spacing) / min(spacing)
    meshes = []
    for part in range(1, int(parts.max()) + 1):
        vertices, faces = _label_mesh(parts, bbox, part, strides, 0)
        xyz = (vertices * relative_spacing)[..., ::-1]
        meshes.append({"xyz": np.round(xyz, 4).flatten().tolist(), "triangles": faces.flatten().tolist()})
    return meshes


def preview_section(image, parts, z0, *, focus_fragment=False):
    from PIL import Image

    contact = ndi.binary_dilation(parts == 2, structure=CONNECTED) & (parts == 1)
    counts = ((parts == 2) if focus_fragment else contact).sum(axis=(1, 2))
    if not counts.any():
        counts = (parts > 0).sum(axis=(1, 2))
    z = int(counts.argmax())
    raw = image[z].astype(np.float32)
    lo, hi = np.percentile(raw, [1, 99])
    raw = (255 * np.clip((raw - lo) / max(float(hi - lo), 1.e-8), 0, 1)).astype(np.uint8)
    rgb = np.repeat(raw[..., None], 3, axis=2)
    for part, color in ((1, (58, 215, 206)), (2, (255, 165, 73))):
        region = parts[z] == part
        rgb[region & ~ndi.binary_erosion(region)] = color
    stream = io.BytesIO()
    plane = Image.fromarray(rgb)
    plane.thumbnail((384, 384))
    plane.save(stream, "PNG")
    return {"z": z + z0, "png": base64.b64encode(stream.getvalue()).decode()}
