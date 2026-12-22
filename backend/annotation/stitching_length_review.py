"""Offline review page that shows how the length of chosen stitched objects was measured.

``build_length_review`` assembles each listed object's mask again from its tiles, runs
``morphology.trace_length`` on it (the function ``measure_morphology`` takes its lengths from,
with the data-edge layers ``stitch_measure`` passes) and draws the raw skeleton and the
corrected line over three projections of the mask. The drawn line must be as long as the
object's ``length_smoothed_um`` in measurements.csv, or the command stops. A reviewer answers
per object whether the line runs once along the whole mitochondrion. Nothing in the work
directory is changed outside the page's own folder. See docs/engineering/stitching.md.
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from annotation.measurements import DUST_SIZE
from annotation.morphology import METHOD_VERSION, LengthTrace, Topology, mask_topology, trace_length, unique_edges
from annotation.stitching import StitchingError, read_csv
from annotation.stitching_const_review import VIEWS, ObjectMasks, Panel, render_page
from annotation.stitching_measure import BBOX_FIELDS, FACES, edge_layers, load_measure_run
from annotation.stitching_review import _prepare_out, _save_png

COLOR_RAW = (31, 78, 156)                      # raw TEASAR skeleton
COLOR_LINE = (26, 160, 60)                     # the corrected line, all of it
COLOR_CAP = (255, 170, 60)                     # casing under the stretches not on the skeleton
COLOR_END = (200, 0, 140)                      # ends of the corrected line
LENGTH_TOLERANCE = 1e-9                        # relative; the same code on the same mask gives 0
QUESTION = "Does the green line run once along the whole mitochondrion, from tip to tip?"
DECISIONS = (("looks_right", "Looks right", "1", "#1a7f37"), ("too_long", "Too long", "2", "#b42318"),
             ("too_short", "Too short", "3", "#9a3c9c"),
             ("not_one_mitochondrion", "Not one mitochondrion", "4", "#1f4e9c"),
             ("unsure", "Unsure", "5", "#8a6100"))
# Copied from measurements.csv as they are.
MEASURED_FIELDS = ("skeleton_length_um", "length_smoothed_um", "end_to_end_um", "tortuosity", "width_mean_nm",
                   "width_median_nm", "width_min_nm", "width_max_nm", "branch_points", "endpoints", "length_method",
                   "touches_edge")
# From the line and the mask: line that is not the smoothed skeleton (um), pieces, pieces over the dust
# size, through-holes.
CHECK_FIELDS = ("cap_ends_um", "pieces", "pieces_over_dust", "through_holes", "euler_number")
EXPORT_FIELDS = ("object_id", "tiles", *MEASURED_FIELDS, *CHECK_FIELDS, "decision", "note", "reviewer", "decided_at")
OBJECTS_FIELDS = EXPORT_FIELDS[:-4] + ("voxel_count", *BBOX_FIELDS)


@dataclass
class LengthReviewResult:
    out: Path
    cards: list[dict]


def read_object_ids(path) -> list[int]:
    """Object ids, one per line, in file order; ``#`` starts a comment, repeats are dropped."""
    path = Path(path)
    if not path.is_file():
        raise StitchingError(f"{path} not found")
    ids = []
    for lineno, raw in enumerate(path.read_text().splitlines(), 1):
        text = raw.split("#", 1)[0].strip()
        if not text:
            continue
        if not (text.isascii() and text.isdigit()):
            raise StitchingError(f"{path}:{lineno}: {text!r} is not an object_id (one per line)")
        ids.append(int(text))
    if not ids:
        raise StitchingError(f"{path} lists no object_id")
    return list(dict.fromkeys(ids))


def select_rows(rows: list[dict], ids: list[int]) -> list[dict]:
    """The measurements.csv rows of ``ids``; refuses ids it lacks and objects without a line."""
    row_of = {int(r["object_id"]): r for r in rows}
    unknown = [i for i in ids if i not in row_of]
    if unknown:
        raise StitchingError("not in measurements.csv: object_id " + ", ".join(map(str, unknown)))
    chosen = [row_of[i] for i in ids]
    if "length_method" not in chosen[0] or "length_smoothed_um" not in chosen[0]:
        raise StitchingError("measurements.csv has no corrected length; it was written by an older stitch_measure. "
                             "Rerun stitch_measure (phase 6)")
    for row in chosen:
        if not row["length_method"]:
            why = row["skipped_reason"] or f"no piece over the {DUST_SIZE}-voxel dust size"
            raise StitchingError(f"object {row['object_id']} has no measured length to draw ({why}); remove it "
                                 "from the list")
    return chosen


def parse_edge_faces(text: str) -> list[tuple[int, int, str]]:
    """The ``edge_faces`` column (``tile:+x;tile:-z``) in the form ``edge_layers`` takes."""
    pairs = [entry.rsplit(":", 1) for entry in text.split(";") if entry]
    return [(0, FACES.index(face), name) for name, face in pairs]


@dataclass(frozen=True)
class DrawnLine:
    """What the page draws, as nm positions in the mask: (n, 2, 3) segments and (n, 3) points."""
    raw: np.ndarray
    line: np.ndarray            # every segment of the corrected line
    placed: np.ndarray          # per segment of ``line``: whether it is not the smoothed skeleton
    ends: np.ndarray            # the two ends of the longest path
    other_ends: np.ndarray      # ends of side branches

    @property
    def lengths_nm(self) -> np.ndarray:
        return np.linalg.norm(self.line[:, 0] - self.line[:, 1], axis=1)

    @property
    def length_nm(self) -> float:
        return float(self.lengths_nm.sum())


def drawn_line(trace: LengthTrace) -> DrawnLine:
    raw, edges = unique_edges(trace.edges), unique_edges(trace.final_edges)     # the line has edges of its own
    degree = np.bincount(edges.ravel(), minlength=len(trace.final))
    main = trace.main[:1] + trace.main[-1:]
    others = [int(i) for i in np.flatnonzero(degree == 1) if i not in main]
    return DrawnLine(trace.vertices[raw], trace.final[edges], trace.moved[edges].any(axis=1),
                     trace.final[main], trace.final[others])


def check_length(drawn: DrawnLine, row: dict, method_version: str) -> None:
    """Refuse to show a line that is not the one ``length_smoothed_um`` was measured on."""
    if not math.isclose(drawn.length_nm / 1000.0, float(row["length_smoothed_um"]), rel_tol=LENGTH_TOLERANCE):
        raise StitchingError(
            f"object {row['object_id']}: the line to draw is {drawn.length_nm / 1000.0!r} um long but "
            f"length_smoothed_um in measurements.csv is {row['length_smoothed_um']}. The page would not show what was "
            f"measured, so it was not written. measurements.csv was made with {method_version!r}, this code is "
            f"{METHOD_VERSION!r}; rerun stitch_measure")


def render_view(mask: np.ndarray, voxel, drawn: DrawnLine, projected: int, horizontal: int,
                vertical: int) -> np.ndarray:
    panel = Panel(mask, voxel, projected, horizontal, vertical)
    layers = ((drawn.line[drawn.placed], COLOR_CAP, 11), (drawn.line, COLOR_LINE, 5), (drawn.raw, COLOR_RAW, 2))
    for segments, color, width in layers:
        for a, b in segments:
            panel.draw.line([panel.pixel(a), panel.pixel(b)], fill=color, width=width)
    for points, radius, fill in ((drawn.other_ends, 5, None), (drawn.ends, 7, COLOR_END)):
        for x, y in map(panel.pixel, points):
            panel.draw.ellipse([x - radius, y - radius, x + radius, y + radius], fill=fill, outline=COLOR_END, width=2)
    return panel.finish()


def _card(index: int, row: dict, drawn: DrawnLine, shape: Topology) -> dict:
    return {
        "id": f"c{index:04d}", **{f: row[f] for f in ("object_id", "tiles", "voxel_count", "edge_faces")},
        **{f: row[f] for f in (*MEASURED_FIELDS, *BBOX_FIELDS)},
        "cap_ends_um": repr(float(drawn.lengths_nm[drawn.placed].sum()) / 1000.0),
        "pieces": len(shape.piece_voxels), "pieces_over_dust": sum(n > DUST_SIZE for n in shape.piece_voxels),
        "piece_voxels": shape.piece_voxels, "through_holes": shape.holes, "euler_number": shape.euler_number,
    }


def build_length_review(work, object_ids, out=None, *, overwrite: bool = False,
                        log=lambda message: None) -> LengthReviewResult:
    work = Path(work)
    run = load_measure_run(work)
    voxel = tuple(float(v) for v in run["voxel_size_zyx_nm"])
    rows = select_rows(read_csv(work / "measurements.csv"), read_object_ids(object_ids))
    masks = ObjectMasks(work)
    out = Path(out) if out is not None else work / "length_review"
    if out.resolve() == work.resolve():
        raise StitchingError("--out is the work directory itself; give the page a folder of its own")
    _prepare_out(out, overwrite)

    cards = []
    for index, row in enumerate(rows):
        mask, window = masks.assemble(row)
        trace = trace_length(mask, voxel, teasar_const_nm=float(run.get("teasar_const_nm", 500.0)),
                             cut_boxes=edge_layers(parse_edge_faces(row["edge_faces"]), masks.tiles, window))
        if trace is None:
            raise StitchingError(f"object {row['object_id']}: measurements.csv has a length but its mask has no "
                                 "skeleton; rerun stitch_measure")
        drawn = drawn_line(trace)
        check_length(drawn, row, run.get("method_version", "unknown"))
        card = _card(index, row, drawn, mask_topology(mask))
        card["images"] = {}
        for name, projected, horizontal, vertical, _ in VIEWS:
            path = f"crops/object{row['object_id']}_{name}.png"
            _save_png(out / path, render_view(mask, voxel, drawn, projected, horizontal, vertical))
            card["images"][name] = path
        cards.append(card)
        log(f"object {index + 1}/{len(rows)} {row['object_id']}: {drawn.length_nm / 1000.0:.4g} um drawn, "
            f"{card['pieces']} piece(s), {card['through_holes']} through-hole(s)")

    digest = hashlib.sha256((work / "measurements.csv").read_bytes())
    digest.update(",".join(r["object_id"] for r in rows).encode())
    (out / "index.html").write_text(render_html(cards, store="length-review-" + digest.hexdigest()[:16]))
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=OBJECTS_FIELDS, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(cards)
    (out / "objects.csv").write_text(buffer.getvalue())
    return LengthReviewResult(out, cards)


# --- page --------------------------------------------------------------------

def _number(text: str, digits: int) -> str:
    return f"{float(text):.{digits}f}" if text else "-"


def _facts(card: dict) -> list[tuple[str, str]]:
    raw, corrected = float(card["skeleton_length_um"]), float(card["length_smoothed_um"])
    sizes, holes = card["piece_voxels"], card["through_holes"]
    pieces = str(len(sizes))
    if len(sizes) > 1:
        shown = ", ".join(f"{n:,}" for n in sizes[:5]) + (", ..." if len(sizes) > 5 else "")
        pieces += f" (voxels: {shown}); only the largest is measured and has a line"
    facts = [
        ("Corrected length", f"{corrected:.3f} \u00b5m, {_number(card['cap_ends_um'], 3)} \u00b5m of it not on the "
                             "skeleton"),
        ("Raw length", f"{raw:.3f} \u00b5m"
                       + (" (shorter than corrected, which is unusual)" if corrected > raw else "")),
        ("End to end", f"{_number(card['end_to_end_um'], 3)} \u00b5m"),
        ("Tortuosity", _number(card["tortuosity"], 2)),
        ("Width mean / median / min / max",
         " / ".join(_number(card[f"width_{k}_nm"], 0) for k in ("mean", "median", "min", "max")) + " nm"),
        ("Branch points", card["branch_points"]),
        ("Length method", card["length_method"]),
        ("Disconnected pieces", pieces),
        ("Through-hole", (f"yes, {holes}" if holes else "no") + f" (Euler number {card['euler_number']})"),
        ("Box (z0 z1 y0 y1 x0 x1, region voxels)", " ".join(card[f] for f in BBOX_FIELDS)),
    ]
    if card["touches_edge"] == "true":
        facts.append(("Cut off at the data edge", f"{card['edge_faces']}; an end there is not carried to a tip"))
    return facts


def _card_html(card: dict, position: int, total: int) -> str:
    e = html.escape
    figures = "".join(
        f'<figure><img src="{e(card["images"][name])}" alt="{e(caption)}" loading="lazy">'
        f"<figcaption>{e(caption)}</figcaption></figure>" for name, _, _, _, caption in VIEWS)
    facts = "\n".join(f"<dt>{e(name)}</dt><dd>{e(value)}</dd>" for name, value in _facts(card))
    return f'''<section class="card" id="{card["id"]}" hidden>
<h2>Object {e(card["object_id"])} <small>card {position} of {total} &middot; tiles {e(card["tiles"])}</small></h2>
<p class="question">{e(QUESTION)}</p>
<dl>{facts}</dl>
<div class="views">{figures}</div>
<label class="note">Note <input type="text" data-note="{card["id"]}" autocomplete="off"></label>
</section>'''


def render_html(cards: list[dict], *, store: str) -> str:
    keep = ("id", *EXPORT_FIELDS[:-4])
    data = {"store": store, "fields": list(EXPORT_FIELDS), "cards": [{k: str(c[k]) for k in keep} for c in cards]}
    intro = INTRO
    for name, color in (("RAW", COLOR_RAW), ("LINE", COLOR_LINE), ("CAP", COLOR_CAP), ("END", COLOR_END)):
        intro = intro.replace(f"__{name}__", "#%02x%02x%02x" % color)
    return render_page("How the length was measured", intro,
                       [_card_html(c, i + 1, len(cards)) for i, c in enumerate(cards)],
                       data, DECISIONS, "length_decisions.csv")


INTRO = '''<p>Each card is one stitched object. The <strong>green line</strong> is what its length is measured on.
<strong>Looks right</strong>: it runs once along the whole mitochondrion (for a closed ring, once round).
<strong>Too long</strong>: it covers a part twice, goes past the other end, or leaves the object.
<strong>Too short</strong>: it misses a part (only the largest connected piece has a line). <strong>Not one mitochondrion</strong>: the object is several, or part of
one. The views are projections, so the line can cross itself in one view without doing so in the object: check all
three. Progress is saved in this browser; export to keep it.</p>
<p><span class="sw" style="background:__LINE__"></span>corrected line &nbsp; <span class="sw" style="background:__CAP__;height:11px"></span>behind
it: stretches that do not follow the skeleton (ends carried to the tips, or a line that replaced it) &nbsp; <span class="sw" style="background:__RAW__;height:2px"></span>raw skeleton
&nbsp; <span style="color:__END__">&#9679;</span> the two ends of the corrected line &nbsp; <span style="color:__END__">&#9675;</span> ends
of side branches &nbsp; grey = the object's footprint &nbsp; black bar = 200 nm. Every view uses the same nm per
pixel on both axes.</p>'''
