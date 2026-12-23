"""Offline review page for two TEASAR const settings on the same stitched objects.

``stitch_measure --compare-teasar-const NM`` writes ``measurements_teasar<NM>.csv`` beside
``measurements.csv``: every object skeletonised a second time, from the same assembled mask,
at another const. ``build_const_review`` takes the core objects whose skeleton has other
branch points or ends in the two files, assembles each one's mask again from its tiles,
draws both skeletons over three projections of it and writes a self-contained page on which
a reviewer answers, per object, whether what the second setting adds sticks out from the
body. Nothing in the work directory is changed. See docs/engineering/stitching.md.
"""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from annotation.measurements import skeletonize_mask
from annotation.morphology import largest_piece
from annotation.stitching import (
    StitchingError,
    load_tile_ids,
    load_tiles_csv,
    open_tile,
    read_csv,
)
from annotation.stitching_deliver import core_flags
from annotation.stitching_measure import (
    LABEL_BOXES_FIELDS,
    assemble_mask,
    box_union,
    load_measure_run,
    padded_window,
    region_box,
)
from annotation.stitching_review import _prepare_out, _save_png

PANEL = 420                                    # pixels, each side of one projection
COLOR_NEW = (217, 95, 2)                       # only in the comparison skeleton
COLOR_BOTH = (31, 78, 156)                     # in both
COLOR_GONE = (150, 60, 170)                    # only in the run's own skeleton
VIEWS = (("xy", 0, 2, 1, "XY: X right, Y down"), ("xz", 1, 2, 0, "XZ: X right, Z down"),
         ("yz", 2, 1, 0, "YZ: Y right, Z down"))  # name, projected axis, horizontal axis, vertical axis
EXPORT_FIELDS = ("object_id", "tiles", "teasar_const_nm", "compare_teasar_const_nm", "branch_points",
                 "compare_branch_points", "endpoints", "compare_endpoints", "length_smoothed_um",
                 "compare_length_smoothed_um", "decision", "note", "reviewer", "decided_at")
OBJECTS_FIELDS = EXPORT_FIELDS[:10] + ("voxel_count", "bbox_z0", "bbox_z1", "bbox_y0", "bbox_y1",
                                       "bbox_x0", "bbox_x1")


@dataclass
class ConstReviewResult:
    out: Path
    cards: list[dict]
    counts: dict[str, int]


def differing_core(rows: list[dict], compare_rows: list[dict]) -> tuple[list[tuple[dict, dict]], dict[str, int]]:
    """The ``(row, compare row)`` pairs of core, measured objects whose branch points or
    skeleton ends differ, in object order, and counts of what was left out."""
    compare_of = {r["object_id"]: r for r in compare_rows}
    if set(compare_of) != {r["object_id"] for r in rows}:
        raise StitchingError("the comparison file does not hold the objects of measurements.csv; "
                             "rerun stitch_measure with --compare-teasar-const")
    pairs, counts = [], {"objects": len(rows), "differ": 0, "differ_not_core": 0, "skipped": 0}
    for row in rows:
        other = compare_of[row["object_id"]]
        if row["skipped_reason"]:
            counts["skipped"] += 1
            continue
        if (row["branch_points"], row["endpoints"]) == (other["branch_points"], other["endpoints"]):
            continue
        counts["differ"] += 1
        if any(core_flags(row).values()):
            counts["differ_not_core"] += 1
            continue
        pairs.append((row, other))
    counts["cards"] = len(pairs)
    return pairs, counts


def _skeleton_edges(skeleton) -> set:
    """Undirected edges as pairs of rounded vertex positions (nm), comparable across skeletons."""
    if skeleton is None:
        return set()
    vertices = np.rint(np.asarray(skeleton.vertices, float)).astype(np.int64)
    points = [tuple(int(x) for x in v) for v in vertices]
    return {tuple(sorted((points[a], points[b]))) for a, b in np.asarray(skeleton.edges).reshape(-1, 2)}


def _ends(edges: set) -> set:
    count: dict = {}
    for a, b in edges:
        count[a] = count.get(a, 0) + 1
        count[b] = count.get(b, 0) + 1
    return {p for p, n in count.items() if n == 1}


class Panel:
    """One projection of ``mask`` (grey), the same nm per pixel on both axes, to draw on."""

    def __init__(self, mask: np.ndarray, voxel, projected: int, horizontal: int, vertical: int):
        footprint = mask.any(axis=projected)
        if horizontal < vertical:
            footprint = footprint.T
        height_nm, width_nm = footprint.shape[0] * voxel[vertical], footprint.shape[1] * voxel[horizontal]
        self.voxel, self.horizontal, self.vertical = voxel, horizontal, vertical
        self.scale = min(PANEL / width_nm, PANEL / height_nm)
        self.size = (max(1, int(width_nm * self.scale)), max(1, int(height_nm * self.scale)))
        grey = Image.fromarray(np.where(footprint, 205, 255).astype(np.uint8))
        self.image = grey.resize(self.size, Image.NEAREST).convert("RGB")
        self.draw = ImageDraw.Draw(self.image)

    def pixel(self, point) -> tuple[float, float]:
        """Where a (Z, Y, X) nm position of the mask lands (voxel i's centre is at i * size)."""
        return tuple((point[a] + self.voxel[a] / 2) * self.scale for a in (self.horizontal, self.vertical))

    def finish(self) -> np.ndarray:
        """The RGB image, ``PANEL`` pixels square, with a 200 nm scale bar."""
        width, height = self.size
        self.draw.line([(8, height - 8), (8 + 200 * self.scale, height - 8)], fill=(0, 0, 0), width=4)
        canvas = Image.new("RGB", (PANEL, PANEL), (255, 255, 255))
        canvas.paste(self.image, ((PANEL - width) // 2, (PANEL - height) // 2))
        return np.asarray(canvas)


def render_view(mask: np.ndarray, voxel, own: set, other: set, projected: int, horizontal: int,
                vertical: int) -> np.ndarray:
    """RGB image of one projection of ``mask`` with both skeletons drawn on it (see ``Panel``)."""
    panel = Panel(mask, voxel, projected, horizontal, vertical)
    draw, pixel = panel.draw, panel.pixel
    layers = ((other - own, COLOR_NEW, 5), (own - other, COLOR_GONE, 3), (own & other, COLOR_BOTH, 2))
    for edges, color, width in layers:
        for a, b in sorted(edges):
            draw.line([pixel(a), pixel(b)], fill=color, width=width)
    dots = ((_ends(other) - _ends(own), COLOR_NEW, 7), (_ends(own) - _ends(other), COLOR_GONE, 5))
    for points, color, radius in dots:
        for p in sorted(points):
            x, y = pixel(p)
            draw.ellipse([x - radius, y - radius, x + radius, y + radius], fill=color)
    return panel.finish()


class ObjectMasks:
    """Assembles objects' masks again from their tiles, exactly as ``stitch_measure`` did."""

    def __init__(self, work):
        work = Path(work)
        tiles = load_tiles_csv(work)
        load_tile_ids(work, tiles)                   # refuses when a tile changed since stitch_ids
        self.tiles = {t.name: t for t in tiles}
        self.order = {t.name: i for i, t in enumerate(sorted(tiles, key=lambda t: t.sort_key))}
        self.region = region_box(tiles)
        object_of = {int(r["global_id"]): int(r["object_id"]) for r in read_csv(work / "objects.csv")}
        self.members: dict[int, list[dict]] = {}
        for r in read_csv(work / "label_boxes.csv"):
            self.members.setdefault(object_of[int(r["global_id"])], []).append(r)

    def assemble(self, row: dict) -> tuple[np.ndarray, tuple[int, ...]]:
        """``(mask, window)`` of a measurements.csv row's object, the window in region
        coordinates. Refuses when the mask no longer has the row's voxel count."""
        object_id = int(row["object_id"])
        labels = self.members[object_id]
        window = padded_window(box_union(tuple(int(r[f]) for f in LABEL_BOXES_FIELDS[3:]) for r in labels),
                               self.region)
        locals_by_tile: dict[str, list[int]] = {}
        for r in labels:
            locals_by_tile.setdefault(r["tile"], []).append(int(r["local_id"]))
        with ExitStack() as stack:
            parts = [(self.tiles[n], stack.enter_context(open_tile(self.tiles[n].path)), ids)
                     for n, ids in sorted(locals_by_tile.items(), key=lambda kv: self.order[kv[0]])]
            mask = assemble_mask(window, parts)
        if int(mask.sum()) != int(row["voxel_count"]):
            raise StitchingError(f"object {object_id}: {int(mask.sum())} voxels in its crop but {row['voxel_count']} "
                                 "in measurements.csv; rerun stitch_measure")
        return mask, window


def build_const_review(work, out=None, *, overwrite: bool = False, log=lambda message: None) -> ConstReviewResult:
    work = Path(work)
    run = load_measure_run(work)
    compare_const, compare_file = run.get("compare_teasar_const_nm"), run.get("compare_file")
    if compare_const is None or not compare_file or not (work / compare_file).exists():
        raise StitchingError("measure_run.json records no comparison run; rerun stitch_measure with "
                             "--compare-teasar-const")
    const = float(run.get("teasar_const_nm", 500.0))
    voxel = tuple(float(v) for v in run["voxel_size_zyx_nm"])
    rows, compare_rows = read_csv(work / "measurements.csv"), read_csv(work / compare_file)
    pairs, counts = differing_core(rows, compare_rows)

    masks = ObjectMasks(work)
    out = Path(out) if out is not None else work / "const_review"
    _prepare_out(out, overwrite)
    cards = []
    for index, (row, other) in enumerate(pairs):
        object_id = int(row["object_id"])
        mask, _ = masks.assemble(row)
        measured = largest_piece(mask)[0]       # the piece stitch_measure skeletonises
        own = _skeleton_edges(skeletonize_mask(measured, voxel, teasar_const_nm=const))
        new = _skeleton_edges(skeletonize_mask(measured, voxel, teasar_const_nm=float(compare_const)))
        images = {}
        for name, projected, horizontal, vertical, _ in VIEWS:
            path = f"crops/object{object_id}_{name}.png"
            _save_png(out / path, render_view(mask, voxel, own, new, projected, horizontal, vertical))
            images[name] = path
        cards.append({
            "id": f"c{index:04d}", "object_id": str(object_id), "tiles": row["tiles"],
            "teasar_const_nm": f"{const:g}", "compare_teasar_const_nm": f"{float(compare_const):g}",
            "branch_points": row["branch_points"], "compare_branch_points": other["branch_points"],
            "endpoints": row["endpoints"], "compare_endpoints": other["endpoints"],
            "length_smoothed_um": row["length_smoothed_um"], "compare_length_smoothed_um": other["length_smoothed_um"],
            "voxel_count": row["voxel_count"], **{f: row[f] for f in OBJECTS_FIELDS[11:]},
            "fewer": int(other["branch_points"] or 0) < int(row["branch_points"] or 0),
            "images": images,
        })
        log(f"object {index + 1}/{len(pairs)} {object_id}: branch points {row['branch_points']} -> "
            f"{other['branch_points']}")

    store = "const-review-" + hashlib.sha256((work / "measurements.csv").read_bytes()
                                             + (work / compare_file).read_bytes()).hexdigest()[:16]
    (out / "index.html").write_text(render_html(cards, store=store, const=const, compare_const=float(compare_const)))
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=OBJECTS_FIELDS, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(cards)
    (out / "objects.csv").write_text(buffer.getvalue())
    return ConstReviewResult(out, cards, counts)


def page_data(cards: list[dict], *, store: str) -> dict:
    """The JSON the page script reads. IDs stay strings."""
    keep = ("id", *EXPORT_FIELDS[:10])
    return {"store": store, "fields": list(EXPORT_FIELDS), "cards": [{k: str(c[k]) for k in keep} for c in cards]}


def _card_html(card: dict, position: int, total: int) -> str:
    e = html.escape
    figures = "".join(
        f'<figure><img src="{e(card["images"][name])}" alt="{e(caption)}" loading="lazy">'
        f"<figcaption>{e(caption)}</figcaption></figure>" for name, _, _, _, caption in VIEWS)
    question = ("Did the purple branch, which only the first setting has, stick out from the body?"
                if card["fewer"] else "Does the orange arm stick out from the body?")
    return f'''<section class="card" id="{card["id"]}" hidden>
<h2>Object {e(card["object_id"])} <small>card {position} of {total} &middot; tiles {e(card["tiles"])}</small></h2>
<p class="question">{e(question)}</p>
<dl><dt>Branch points</dt><dd>{e(card["branch_points"])} at {e(card["teasar_const_nm"])} nm &rarr; {e(card["compare_branch_points"])} at {e(card["compare_teasar_const_nm"])} nm</dd>
<dt>Skeleton ends</dt><dd>{e(card["endpoints"])} &rarr; {e(card["compare_endpoints"])}</dd>
<dt>Smoothed length (&micro;m)</dt><dd>{e(card["length_smoothed_um"])} &rarr; {e(card["compare_length_smoothed_um"])}</dd>
<dt>Box (z0 z1 y0 y1 x0 x1, region voxels)</dt><dd>{" ".join(e(str(card[f])) for f in OBJECTS_FIELDS[11:])}</dd></dl>
<div class="views">{figures}</div>
<label class="note">Note <input type="text" data-note="{card["id"]}" autocomplete="off"></label>
</section>'''


def render_html(cards: list[dict], *, store: str, const: float, compare_const: float) -> str:
    intro = INTRO.replace("__CONST__", f"{const:g}").replace("__COMPARE__", f"{compare_const:g}")
    return render_page(f"TEASAR const {const:g} vs {compare_const:g}", intro,
                       [_card_html(c, i + 1, len(cards)) for i, c in enumerate(cards)],
                       page_data(cards, store=store), DECISIONS, "const_decisions.csv")


def render_page(title: str, intro: str, cards_html: list[str], data: dict, decisions, export_name: str) -> str:
    """A self-contained review page. ``decisions`` are ``(value, label, key, colour)``, one button
    each; ``data`` is what ``page_data`` returns."""
    e = html.escape
    data = {**data, "export_name": export_name, "keys": {key.lower(): value for value, _, key, _ in decisions}}
    css = "\n".join(f"button.{value} {{ border-color: {color}; color: {color}; }} "
                    f"button.{value}.chosen {{ background: {color}; color: #fff; }}" for value, _, _, color in decisions)
    buttons = "\n".join(f'<button class="{value}" data-decision="{value}">{e(label)} ({e(key)})</button>'
                        for value, label, key, _ in decisions)
    return (PAGE.replace("__TITLE__", e(title)).replace("__CSS__", css).replace("__BUTTONS__", buttons)
            .replace("__EXPORT_NAME__", e(export_name)).replace("__INTRO__", intro)
            .replace("__CARDS__", "\n".join(cards_html))
            .replace("__DATA__", json.dumps(data, ensure_ascii=True).replace("</", "<\\/")))


DECISIONS = (("yes", "Yes", "Y", "#1a7f37"), ("no", "No", "N", "#b42318"), ("unsure", "Unsure", "U", "#8a6100"))
INTRO = '''<p>Each card is one core stitched object whose skeleton has other branch points or ends at TEASAR const
__COMPARE__ nm than at __CONST__ nm. Answer <strong>Yes</strong> if what the __COMPARE__ nm setting adds (orange)
is a part of the mitochondrion that sticks out from its body, <strong>No</strong> if it is a bump, a second path
inside a wide body, or the object is not one mitochondrion, <strong>Unsure</strong> otherwise. With several orange
pieces that differ, answer for the majority and say so in the note. Progress is saved in this browser; export to keep it.</p>
<p><span class="sw" style="background:#d95f02"></span>only at __COMPARE__ nm &nbsp; <span class="sw" style="background:#1f4e9c"></span>in both
&nbsp; <span class="sw" style="background:#963caa"></span>only at __CONST__ nm &nbsp; grey = the object's footprint &nbsp; dots = skeleton ends
&nbsp; black bar = 200 nm. Every view uses the same nm per pixel on both axes.</p>'''

PAGE = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>__TITLE__</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body { font: 15px/1.4 system-ui, sans-serif; margin: 0; color: #1c1c1c; background: #f4f4f2; }
header { position: sticky; top: 0; background: #fff; border-bottom: 1px solid #ccc; padding: 8px 14px;
  display: flex; flex-wrap: wrap; gap: 8px; align-items: center; z-index: 2; }
button { font: inherit; padding: 5px 12px; border: 1px solid #888; border-radius: 4px; background: #fff; cursor: pointer; }
__CSS__
main { padding: 12px 16px 40px; max-width: 1340px; margin: 0 auto; }
.card { background: #fff; border: 1px solid #ccc; border-radius: 6px; padding: 12px 16px; }
h2 { margin: 0 0 6px; font-size: 18px; } h2 small { font-weight: normal; color: #555; font-size: 13px; }
.question { font-weight: 600; margin: 0 0 8px; }
dl { display: grid; grid-template-columns: max-content 1fr; gap: 2px 14px; margin: 0 0 10px; } dt { color: #555; } dd { margin: 0; }
.views { display: flex; flex-wrap: wrap; gap: 12px; } figure { margin: 0; }
img { max-width: 100%; height: auto; border: 1px solid #ddd; display: block; } figcaption { font-size: 13px; color: #555; }
.sw { display: inline-block; width: 22px; height: 5px; vertical-align: middle; margin-right: 4px; }
.note { display: block; margin-top: 10px; } .note input { width: min(680px, 80%); font: inherit; padding: 3px 6px; }
.warn { background: #fff4ce; border: 1px solid #c9a400; padding: 6px 10px; border-radius: 4px; }
</style></head><body>
<header>
<button id="prev" title="Previous (left arrow)">&larr;</button>
__BUTTONS__
<button id="next" title="Next (right arrow)">&rarr;</button>
<span id="position"></span><span id="progress"></span>
<label><input type="checkbox" id="undecided-only"> Undecided only</label>
<label>Reviewer <input type="text" id="reviewer" autocomplete="off"></label>
<button id="export">Export __EXPORT_NAME__</button>
<label>Import <input type="file" id="import" accept=".csv,text/csv"></label>
<span id="message"></span>
</header>
<main>
<p class="warn" id="storage-warning" hidden>This browser is not saving progress for this page. Export regularly.</p>
__INTRO__
<p id="empty" hidden>No cards to show. Untick "Undecided only" to see decided cards.</p>
__CARDS__
</main>
<script type="application/json" id="review-data">__DATA__</script>
<script>
(function () {
  var data = JSON.parse(document.getElementById("review-data").textContent), cards = data.cards, storeKey = data.store;
  var decisions = Object.keys(data.keys).map(function (k) { return data.keys[k]; });
  function $(id) { return document.getElementById(id); }
  var state = {};
  try { state = JSON.parse(localStorage.getItem(storeKey)) || {}; } catch (e) { $("storage-warning").hidden = false; }
  state.decisions = state.decisions || {}; state.notes = state.notes || {};
  var current = Math.min(state.current || 0, Math.max(cards.length - 1, 0)), notes = {};
  $("reviewer").value = state.reviewer || "";
  function save() {
    state.current = current; state.reviewer = $("reviewer").value;
    try { localStorage.setItem(storeKey, JSON.stringify(state)); } catch (e) { $("storage-warning").hidden = false; }
  }
  Array.prototype.forEach.call(document.querySelectorAll("input[data-note]"), function (el) {
    var id = el.getAttribute("data-note"); notes[id] = el; el.value = state.notes[id] || "";
    el.addEventListener("input", function () { state.notes[id] = el.value; save(); });
  });
  function decisionOf(i) { var d = state.decisions[cards[i].id]; return d ? d.decision : ""; }
  function shown(i) { return !$("undecided-only").checked || !decisionOf(i); }
  function find(from, step) { for (var i = from + step; i >= 0 && i < cards.length; i += step) if (shown(i)) return i; return -1; }
  function render() {
    var any = false, decided = 0;
    cards.forEach(function (c, i) { var on = i === current && shown(i); $(c.id).hidden = !on; any = any || on; if (decisionOf(i)) decided++; });
    $("empty").hidden = any;
    $("position").textContent = any ? "Card " + (current + 1) + " of " + cards.length : "";
    $("progress").textContent = decided + " / " + cards.length + " decided";
    Array.prototype.forEach.call(document.querySelectorAll("button[data-decision]"), function (b) {
      b.classList.toggle("chosen", any && decisionOf(current) === b.getAttribute("data-decision"));
    });
    save();
  }
  function settle() {
    if (cards.length && !shown(current)) { var i = find(current, 1); if (i < 0) i = find(current, -1); if (i >= 0) current = i; }
    render();
  }
  function go(step) { var i = find(current, step); if (i >= 0) current = i; render(); }
  function decide(value) {
    if (!cards.length || !shown(current)) return;
    state.decisions[cards[current].id] = { decision: value, reviewer: $("reviewer").value, decided_at: new Date().toISOString() };
    var i = find(current, 1); if (i >= 0) current = i;
    settle();
  }
  function csvField(v) { v = String(v == null ? "" : v); return /[",\n\r]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; }
  function parseCsv(text) {
    var rows = [], row = [], field = "", quoted = false;
    for (var i = 0; i < text.length; i++) {
      var ch = text[i];
      if (quoted) { if (ch === '"') { if (text[i + 1] === '"') { field += '"'; i++; } else quoted = false; } else field += ch; }
      else if (ch === '"') quoted = true;
      else if (ch === ",") { row.push(field); field = ""; }
      else if (ch === "\n" || ch === "\r") { if (ch === "\r" && text[i + 1] === "\n") i++; row.push(field); rows.push(row); row = []; field = ""; }
      else field += ch;
    }
    if (field || row.length) { row.push(field); rows.push(row); }
    return rows;
  }
  Array.prototype.forEach.call(document.querySelectorAll("button[data-decision]"), function (b) {
    b.addEventListener("click", function () { decide(b.getAttribute("data-decision")); });
  });
  $("prev").addEventListener("click", function () { go(-1); });
  $("next").addEventListener("click", function () { go(1); });
  $("undecided-only").addEventListener("change", function () { this.blur(); settle(); });
  $("reviewer").addEventListener("input", save);
  document.addEventListener("keydown", function (e) {
    if (e.target && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) && e.target.type !== "checkbox") return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    var key = e.key.toLowerCase(), step = { arrowright: 1, arrowleft: -1 }[key];
    if (step) { e.preventDefault(); go(step); }
    else if (data.keys.hasOwnProperty(key)) { e.preventDefault(); decide(data.keys[key]); }
  });
  $("export").addEventListener("click", function () {
    var lines = [data.fields.join(",")], n = 0;
    cards.forEach(function (c) {
      var d = state.decisions[c.id], note = state.notes[c.id] || "";
      if (!d && !note) return;
      if (d) n++;
      lines.push(data.fields.map(function (f) {
        if (f === "note") return csvField(note);
        if (f === "decision") return csvField(d ? d.decision : "");
        if (f === "reviewer") return csvField(d ? (d.reviewer || $("reviewer").value) : $("reviewer").value);
        if (f === "decided_at") return csvField(d ? d.decided_at : "");
        return csvField(c[f]);
      }).join(","));
    });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([lines.join("\n") + "\n"], { type: "text/csv" }));
    a.download = data.export_name; document.body.appendChild(a); a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 0);
    $("message").textContent = "Exported " + n + " decision(s).";
  });
  $("import").addEventListener("change", function () {
    var file = this.files[0], input = this; if (!file) return;
    var reader = new FileReader();
    reader.onload = function () {
      var rows = parseCsv(String(reader.result)), head = rows.shift() || [], byId = {}, used = 0, skipped = 0;
      cards.forEach(function (c) { byId[c.object_id] = c; });
      rows.forEach(function (r) {
        if (!r.join("")) return;
        var o = {}; head.forEach(function (h, j) { o[h.trim()] = (r[j] || "").trim(); });
        var c = byId[o.object_id];
        if (!c) { skipped++; return; }
        if (decisions.indexOf(o.decision) >= 0) state.decisions[c.id] = { decision: o.decision, reviewer: o.reviewer, decided_at: o.decided_at };
        if (o.note) { state.notes[c.id] = o.note; notes[c.id].value = o.note; }
        used++;
      });
      $("message").textContent = "Imported " + used + " row(s); skipped " + skipped + " not on this page.";
      input.value = ""; settle();
    };
    reader.readAsText(file);
  });
  render();
})();
</script></body></html>
'''
