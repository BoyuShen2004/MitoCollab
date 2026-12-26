"""Stitching phase 7b: the deliverable for the scientist.

Builds a delivery folder from a validated work directory (phases 1-6 with
region data):

- ``mitochondria.csv``: one row per object that reaches into the region and
  was not excluded by reviewers, with volume, length, region share, flags,
  bounding box, centroid and the ``core`` flag;
- ``summary.csv``: counts and volume/length statistics for all and core objects;
- ``excluded.csv``: objects left out because reviewers judged one of their
  labels not to be a mitochondrion;
- ``README.md``: what every column means, how the numbers were made, the
  known limits and provenance, in plain language.

No tile is read: everything comes from the phase 2-6 outputs, ``stitch_border_stops`` included. The design is in
``docs/engineering/stitching.md``.
"""

from __future__ import annotations

import csv
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from annotation.measurements import CROP_PAD, DUST_SIZE, SKIPPED_CROP_LIMIT, TEASAR_CONST_NM
from annotation.morphology import (
    END_CAP_FACTOR,
    END_DIRECTION_NM,
    END_TRIM_FACTOR,
    FRAGMENTED_SHARE,
    LONGEST_FACTOR,
    METHOD_CENTRE_CURVE,
    METHOD_SKELETON,
    METHOD_WAVEFRONT,
    MORPHOLOGY_FIELDS,
    SHORT_OBJECT_ASPECT,
    SMOOTH_PASSES,
    SMOOTH_WINDOW_NM,
    SURFACE_SIGMA_NM,
    WAVEFRONT_TOLERANCE,
)
from annotation.stitching import (
    IN_REGION,
    REGION_VOXELS,
    StitchingError,
    _listing,
    _pair_key,
    code_revision,
    csv_fields,
    file_sha256,
    load_tiles_csv,
    read_csv,
    read_decisions,
    write_csv,
)
from annotation.stitching_measure import BBOX_FIELDS, CENTER_FIELDS, load_measure_run
from annotation.stitching_validate import check_consistency

# The reasons a measurements.csv row gives by itself, and the ones only a delivery knows.
MEASURED_REASONS = ("cut_off_at_data_edge", "crosses_region_boundary", "touches_unproofread_tile",
                    "unresolved_contacts")
STOPS_AT_TILE_BORDER, TOO_SMALL = "stops_at_tile_border", "too_small"
NOT_CORE_REASONS = (*MEASURED_REASONS, STOPS_AT_TILE_BORDER, TOO_SMALL)
# Written by stitch_border_stops, with the SHA-256 of the files it was made from.
BORDER_STOPS = "border_stops.csv"
BORDER_STOPS_RUN = "border_stops_run.json"
BORDER_STOPS_INPUTS = ("measurements.csv", "objects.csv", "tile_ids.csv")
# --length-notes: a reviewer's doubts about single lengths.
LENGTH_NOTE_FIELDS = ("mito_id", "length_um", "length_note", "reason")
LENGTH_NOTES = ("too_short", "too_long", "uncertain")
LENGTH_NOTE_TOLERANCE = 1e-6        # relative, between the length a reviewer saw and the measured one
# The layout of the delivery files. Raise it whenever a column or metric is added, removed,
# renamed, moved or changes meaning, and say what changed in ``readme_changes_lines``.
#   1: the first deliveries, with the morphology columns appended (raw cable length in length_um).
#   2: length_um and longest_path_um are the corrected (smoothed, end-capped) lengths; the raw
#      ones moved to the end as length_raw_um and longest_path_raw_um; summary length_um_* use
#      the corrected length and the raw statistics are length_raw_um_*.
#   3: surface_volume_um3 added (before the raw lengths), the volume enclosed by the surface that
#      surface_area_um2 measures; sphericity is computed from those two (morphology/7), and
#      surface_area_um2 and sphericity values changed with morphology/7.
#   4: objects without a skeleton (every piece under the dust size) have length_status no_skeleton
#      and empty length_um and length_raw_um (they were measured with length 0), so they drop out of
#      the summary length statistics; summary metric length_no_skeleton added at the end.
#   5: width_mean_nm, width_median_nm and width_min_nm changed meaning (morphology/8): measured along
#      the corrected centreline between the tips, and equal to the largest inscribed diameter for
#      objects without a stretch between their tips. No column added, removed or moved.
#   6: n_pieces, outside_largest_frac and fragmented added (before the raw lengths); lengths, widths,
#      skeleton counts, surface and sphericity are of the largest connected piece (morphology/9);
#      length_method can be wavefront; closed rings have empty end_to_end_um and tortuosity; summary
#      metrics length_method_wavefront and fragmented added at the end.
#   7: stops_at_tile_border and too_small added as columns, not-core reasons and summary metrics, and
#      length_note and length_note_reason as columns (before the raw lengths); objects with a length_note
#      are left out of the summary length_um_* and length_raw_um_* statistics; summary metrics
#      length_noted and length_used count those left out and those used.
DELIVERY_FORMAT_VERSION = 7
# Measurements older than this method hold lengths that can double back or cover scraps; they are
# refused by the version recorded in measure_run.json.
OLDEST_METHOD = 9
# measurements.csv columns that are delivered under another name (the delivery's primary length).
CORRECTED_LENGTHS = {"length_um": "length_smoothed_um", "longest_path_um": "longest_path_smoothed_um"}
RAW_LENGTHS = {"length_raw_um": "skeleton_length_um", "longest_path_raw_um": "longest_path_um"}
DELIVERED_MORPHOLOGY = tuple(f for f in MORPHOLOGY_FIELDS if f not in CORRECTED_LENGTHS.values())
MITO_FIELDS = ("mito_id", "volume_um3", "length_um", "volume_in_region_um3", "frac_in_region", "n_tiles", "tiles",
               "cut_off_at_data_edge", "crosses_region_boundary", "touches_unproofread_tile", "length_status",
               *BBOX_FIELDS, *CENTER_FIELDS, "core", "not_core_reasons",
               # Added after the first deliveries. New columns go at the end, before the raw lengths.
               *DELIVERED_MORPHOLOGY,
               STOPS_AT_TILE_BORDER, TOO_SMALL, "length_note", "length_note_reason",
               # Kept only for comparison with format 1 deliveries; always last.
               *RAW_LENGTHS)
SUMMARY_FIELDS = ("metric", "all", "core")
SUMMARY_METRICS = ("objects", "multi_tile", "length_measured", "length_skipped_too_large",
                   "cut_off_at_data_edge", "crosses_region_boundary", "touches_unproofread_tile",
                   "unresolved_contacts", "volume_um3_median", "volume_um3_p90", "volume_um3_max",
                   "length_um_median", "length_um_p90", "length_um_max",
                   # Added later: new metrics go at the end.
                   "length_raw_um_median", "length_raw_um_p90", "length_raw_um_max",
                   "short_object", "length_method_skeleton", "length_method_centre_curve",
                   "length_no_skeleton", "length_method_wavefront", "fragmented",
                   STOPS_AT_TILE_BORDER, TOO_SMALL, "length_noted", "length_used")
EXCLUDED_FIELDS = ("mito_id", "excluded_global_ids", "n_tiles", "tiles", "volume_um3", "reaches_region")
DELIVERY_FILES = ("mitochondria.csv", "summary.csv", "excluded.csv", "README.md")
MEASURED, SKIPPED_TOO_LARGE, NO_SKELETON = "measured", "skipped_too_large", "no_skeleton"


def _bool(flag: bool) -> str:
    return "true" if flag else "false"


# --- inputs ------------------------------------------------------------------

def read_exclusions(path, objects: dict[int, int], *, what: str = "global id",
                    source: str = "objects.csv") -> dict[int, list[int]]:
    """``{object_id: [global ids]}`` for the global IDs listed in ``path`` (one
    per line; blank lines, ``#`` comments and a ``global_id`` header are
    ignored). Refuses non-integers and IDs that are not in objects.csv.

    ``measure_volume`` passes label IDs (``what="label id"``, header
    ``label_id``) with each label as its own object."""
    header = what.replace(" ", "_")
    bad, unknown, excluded = [], [], {}
    for lineno, raw in enumerate(Path(path).read_text().splitlines(), 1):
        line = raw.split("#", 1)[0].strip().rstrip(",")
        if not line or (lineno == 1 and line.lower() == header):
            continue
        if not line.isdigit():
            bad.append(f"{path}:{lineno}: {raw.strip()!r} is not a {what}")
            continue
        g = int(line)
        if g not in objects:
            unknown.append(f"{path}:{lineno}: {what} {g} is not in {source}")
            continue
        ids = excluded.setdefault(objects[g], [])
        if g not in ids:
            ids.append(g)
    problems = []
    if bad:
        problems.append(_listing(f"lines that are not {what}s", bad))
    if unknown:
        problems.append(_listing(f"excluded {what}s that match no label", unknown))
    if problems:
        raise StitchingError("\n".join(problems))
    return {o: sorted(ids) for o, ids in excluded.items()}


@dataclass
class DecisionStats:
    counts: dict[str, int]              # yes/no/unsure/undecided over all candidates
    in_region: dict[str, int] | None    # the same over in_region candidates, when known
    auto_rules: list[str]               # reviewer names in decisions_auto.csv
    auto_accepted: int                  # auto-accepted pairs used ("yes" in decisions_resolved.csv)
    spot_checks: list[dict]             # {file, checked, agreed, reviewers}

    @property
    def decided(self) -> int:
        return self.counts["yes"] + self.counts["no"] + self.counts["unsure"]


def decision_stats(work: Path, resolved: list[dict], auto_path=None, spot_check_paths=()) -> DecisionStats:
    counts = dict.fromkeys(("yes", "no", "unsure", "undecided"), 0)
    for r in resolved:
        counts[r["decision"]] += 1
    in_region = None
    if IN_REGION in csv_fields(work / "candidates.csv"):
        flag = {_pair_key(c): c[IN_REGION] == "true" for c in read_csv(work / "candidates.csv")}
        in_region = dict.fromkeys(counts, 0)
        for r in resolved:
            if flag.get(_pair_key(r)):
                in_region[r["decision"]] += 1
    decision_of = {_pair_key(r): r["decision"] for r in resolved}

    if auto_path is None and (work / "decisions_auto.csv").exists():
        auto_path = work / "decisions_auto.csv"
    auto_keys, rules = set(), []
    if auto_path is not None:
        unused = []
        for row in read_decisions([auto_path]):
            key = _pair_key(row)
            if decision_of.get(key) != "yes":
                unused.append(f"{row['_source']}: seam {key[0]} {key[1]}:{key[2]} -> {key[3]}:{key[4]} is "
                              f"{decision_of.get(key, 'not a candidate')!r} in decisions_resolved.csv")
            auto_keys.add(key)
            if row["reviewer"] not in rules:
                rules.append(row["reviewer"])
        if unused:
            raise StitchingError(_listing(f"{auto_path} was not used by stitch_objects; pass the auto decisions "
                                          "stitch_objects used with --auto-decisions", unused))

    spot_checks = []
    for path in spot_check_paths:
        rows = [r for r in read_decisions([path]) if (r.get("decision") or "").strip()]
        stray = [f"{r['_source']}: seam {r['seam']} {r['tile_a']}:{r['label_a']} -> {r['tile_b']}:{r['label_b']}"
                 for r in rows if _pair_key(r) not in auto_keys]
        if stray:
            raise StitchingError(_listing(f"{path}: spot-check rows that are not auto-accepted pairs", stray))
        spot_checks.append({"file": Path(path).name, "checked": len(rows),
                            "agreed": sum(r["decision"].strip().lower() == "yes" for r in rows),
                            "reviewers": sorted({r.get("reviewer", "") for r in rows} - {""})})
    return DecisionStats(counts, in_region, rules, len(auto_keys), spot_checks)


def carry_stats(work: Path, resolved: list[dict]) -> dict | None:
    """What ``stitch_carry_decisions`` carried into this work directory, or
    ``None`` when it was not used: the earlier work directory, how many
    earlier decisions were invalidated, and how many carried decisions are
    still the decision ``stitch_objects`` used (a reviewer may have changed
    one on the review page afterwards)."""
    path = work / "carry_run.json"
    if not path.exists():
        return None
    run = json.loads(path.read_text())
    carried_file = Path(run.get("carried_file") or work / "decisions_carried.csv")
    decision_of = {_pair_key(r): r["decision"] for r in resolved}
    carried = read_decisions([carried_file]) if carried_file.exists() else []
    kept = sum(decision_of.get(_pair_key(r)) == r["decision"].strip().lower() for r in carried)
    return {"old_work": run.get("old_work", ""), "carried": len(carried), "kept": kept,
            "invalidated": int(run.get("counts", {}).get("invalidated", 0)), "finished_at": run.get("finished_at", "")}


def read_border_stops(work) -> tuple[set[int], dict]:
    """The objects in ``border_stops.csv``, and ``border_stops_run.json``. Refused unless
    ``stitch_border_stops`` ran on the current measurements.csv, objects.csv and tile_ids.csv."""
    work = Path(work)
    rerun = "run stitch_border_stops (after stitch_measure)"
    missing = [name for name in (BORDER_STOPS, BORDER_STOPS_RUN) if not (work / name).exists()]
    if missing:
        raise StitchingError(f"{' and '.join(missing)} not found in {work}; {rerun}")
    try:
        run = json.loads((work / BORDER_STOPS_RUN).read_text())
        recorded, stops = dict(run["sha256"]), int(run["counts"]["stops"])
    except (ValueError, KeyError, TypeError):
        raise StitchingError(f"{BORDER_STOPS_RUN} cannot be read; {rerun} again") from None
    changed = [name for name in BORDER_STOPS_INPUTS if recorded.get(name) != file_sha256(work / name)]
    if changed:
        raise StitchingError(f"{BORDER_STOPS} is out of date: {', '.join(changed)} changed since it was made; "
                             f"{rerun} again")
    rows = read_csv(work / BORDER_STOPS)
    if len(rows) != stops:
        raise StitchingError(f"{BORDER_STOPS} has {len(rows)} row(s) but its run wrote {stops}; {rerun} again")
    return {int(r["object_id"]) for r in rows}, run


def read_length_notes(path, measured: dict[int, dict]) -> dict[int, dict]:
    """``{object_id: {"length_note", "reason"}}`` from a reviewer's CSV (``LENGTH_NOTE_FIELDS``; other
    columns are ignored). ``measured`` is measurements.csv by object. Refuses, listing every problem,
    unless each note names one measured object once, holds one of ``LENGTH_NOTES``, and was made on the
    length the object has now."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as fh:       # spreadsheets write a BOM
            reader = csv.DictReader(fh)
            rows = [(reader.line_num, r) for r in reader]
            fields = reader.fieldnames or []
    except (OSError, UnicodeDecodeError) as exc:
        raise StitchingError(f"{path}: cannot be read ({exc})") from None
    problems: dict[str, list[str]] = {}

    def report(title, line, text):
        problems.setdefault(title, []).append(f"{path}:{line}: {text}")

    absent = [f for f in LENGTH_NOTE_FIELDS if f not in fields]
    if absent:
        report("missing columns", 1, ", ".join(absent))
    notes, first_line = {}, {}
    for line, r in rows:
        if None in r:
            report("rows with more cells than columns", line, "quote a reason that contains a comma")
        cell = {f: (r.get(f) or "").strip() for f in LENGTH_NOTE_FIELDS}
        if "length_note" in fields and cell["length_note"] not in LENGTH_NOTES:
            report("unknown length_note values", line,
                   f"{cell['length_note']!r} is not one of {', '.join(LENGTH_NOTES)}")
        if "mito_id" not in fields:
            continue
        text = cell["mito_id"]
        o = int(text) if text.isascii() and text.isdigit() else None
        if o not in measured:
            report("unknown mito_ids", line, f"{text!r} is not in measurements.csv")
            continue
        if o in first_line:
            report("mito_ids listed more than once", line, f"{o} is already on line {first_line[o]}")
        first_line.setdefault(o, line)
        notes[o] = {"length_note": cell["length_note"], "reason": cell["reason"]}
        if "length_um" not in fields:
            continue
        m = measured[o]
        if not m["skeleton_length_um"] or not m.get("length_method"):
            report("notes on objects without a measured length", line, f"{o} has no length_um")
            continue
        length = float(m["length_smoothed_um"])
        try:
            seen = float(cell["length_um"])
        except ValueError:
            seen = math.nan
        if not abs(seen - length) <= LENGTH_NOTE_TOLERANCE * length:       # also refuses nan
            report("lengths that differ from the measurement (the note was made on another length)", line,
                   f"{o} has length_um {length!r}, the note says {cell['length_um']!r}")
    if problems:
        # Every line, not _listing's first 50: the reviewer fixes the file in one go.
        raise StitchingError("\n".join("\n  ".join([f"{title} ({len(lines)}):", *lines])
                                       for title, lines in problems.items()))
    return notes


def check_method_version(run: dict) -> None:
    """Refuse measurements made with a method older than ``OLDEST_METHOD``. A run that recorded no
    version is older still, or lacks columns that ``mito_row`` asks for."""
    version = re.match(r"morphology/(\d+)", str(run.get("method_version", "")))
    if version and int(version[1]) < OLDEST_METHOD:
        raise StitchingError(f"measurements.csv was measured with {version[0]}, whose lengths can turn "
                             "back at the ends or include disconnected scraps (fixed in "
                             f"morphology/{OLDEST_METHOD}). Rerun stitch_measure (phase 6)")


# --- tables ------------------------------------------------------------------

def core_flags(r: dict) -> dict[str, bool]:
    """The ``MEASURED_REASONS`` of a measurements.csv row. An object is core when none holds and,
    in a delivery, it neither stops at a tile border nor is too small (``mito_row``).
    ``crosses_region_boundary`` is false for a run without region data."""
    return {
        "cut_off_at_data_edge": r["touches_edge"] == "true",
        "crosses_region_boundary": r.get("crosses_region_boundary") == "true",
        "touches_unproofread_tile": int(r["unproofread_tiles"]) > 0,
        "unresolved_contacts": int(r["unresolved_contacts"]) > 0,
    }


def mito_row(r: dict, voxel_nm3: float, *, stops_at_border: bool | None = None, min_voxels: int = 0,
             note: dict | None = None) -> tuple[dict, dict[str, bool]]:
    """One mitochondria.csv row from a measurements.csv row, and its ``NOT_CORE_REASONS``.
    ``stops_at_border`` is ``None`` when tile borders were not checked: the column is then empty,
    since "false" would say they were. ``note`` is the object's entry of ``read_length_notes``."""
    flags = {**core_flags(r), STOPS_AT_TILE_BORDER: stops_at_border,
             TOO_SMALL: min_voxels > 0 and int(r["voxel_count"]) < min_voxels}
    if r["skeleton_length_um"]:
        # Every object that was not skipped has a corrected length (0.0 when it has no skeleton); only a
        # measurements.csv written before the corrected length existed lacks it.
        if not r.get("length_smoothed_um"):
            raise StitchingError(f"measurements.csv: object {r['object_id']} has a raw length but no "
                                 "length_smoothed_um, which the delivery's length_um needs; it was written by "
                                 "an older stitch_measure. Rerun stitch_measure (phase 6)")
        # Sphericity comes from the surface's own enclosed volume (morphology/7), which the
        # delivery must carry alongside the area; a measurements.csv from before has only the area.
        if r.get("surface_area_um2") and not r.get("surface_volume_um3"):
            raise StitchingError(f"measurements.csv: object {r['object_id']} has a surface area but no "
                                 "surface_volume_um3, which sphericity is computed from; it was written by an "
                                 "older stitch_measure. Rerun stitch_measure (phase 6)")
        # length_method is empty exactly when the skeletoniser made no skeleton (every piece under the
        # dust size); it tells those objects apart from measured ones, so it must be there.
        if "length_method" not in r:
            raise StitchingError(f"measurements.csv: object {r['object_id']} has no length_method column, which "
                                 "tells objects without a skeleton apart; it was written by an older "
                                 "stitch_measure. Rerun stitch_measure (phase 6)")
        # n_pieces and the two columns after it say what the length leaves out (morphology/9).
        if not r.get("n_pieces"):
            raise StitchingError(f"measurements.csv: object {r['object_id']} has no n_pieces, which says whether its "
                                 "length covers all of it; it was written by an older stitch_measure. Rerun "
                                 "stitch_measure (phase 6)")
        status = MEASURED if r["length_method"] else NO_SKELETON
    elif r["skipped_reason"] == SKIPPED_CROP_LIMIT:
        status = SKIPPED_TOO_LARGE
    else:
        raise StitchingError(f"measurements.csv: object {r['object_id']} has no length and skipped_reason "
                             f"{r['skipped_reason']!r}")
    reasons = [name for name in NOT_CORE_REASONS if flags[name]]
    row = {
        "mito_id": r["object_id"], "volume_um3": r["volume_um3"], "length_um": r.get("length_smoothed_um", ""),
        "volume_in_region_um3": repr(int(r[REGION_VOXELS]) * voxel_nm3 / 1e9),
        "frac_in_region": r["frac_in_region"], "n_tiles": len(r["tiles"].split(";")), "tiles": r["tiles"],
        "cut_off_at_data_edge": _bool(flags["cut_off_at_data_edge"]),
        "crosses_region_boundary": _bool(flags["crosses_region_boundary"]),
        "touches_unproofread_tile": _bool(flags["touches_unproofread_tile"]),
        "length_status": status,
        **{f: r[f] for f in (*BBOX_FIELDS, *CENTER_FIELDS)},
        "core": _bool(not reasons), "not_core_reasons": ";".join(reasons),
        **{f: r.get(CORRECTED_LENGTHS.get(f, f), "") for f in DELIVERED_MORPHOLOGY},
        STOPS_AT_TILE_BORDER: "" if stops_at_border is None else _bool(stops_at_border),
        TOO_SMALL: _bool(flags[TOO_SMALL]),
        "length_note": note["length_note"] if note else "", "length_note_reason": note["reason"] if note else "",
        **{f: r.get(source, "") for f, source in RAW_LENGTHS.items()},
    }
    if status == NO_SKELETON:       # no length was measured: empty, not 0
        row["length_um"] = row["length_raw_um"] = ""
    return row, flags


def _stats(values: list[float]) -> tuple[str, str, str]:
    if not values:
        return "", "", ""
    return (repr(float(np.median(values))), repr(float(np.percentile(values, 90))), repr(float(max(values))))


def summarise(rows: list[dict], flags: list[dict], *, borders_checked: bool = True) -> dict[str, object]:
    """The ``SUMMARY_METRICS`` of ``rows``. Without ``borders_checked`` the tile-border count is
    empty, not 0, however many rows there are."""
    volumes = [float(r["volume_um3"]) for r in rows]
    measured = [r for r in rows if r["length_status"] == MEASURED]
    trusted = [r for r in measured if not r.get("length_note")]     # a doubtful length is in no statistic
    out: dict[str, object] = {
        "objects": len(rows), "multi_tile": sum(r["n_tiles"] > 1 for r in rows),
        "length_measured": len(measured),
        "length_skipped_too_large": sum(r["length_status"] == SKIPPED_TOO_LARGE for r in rows),
        "length_no_skeleton": sum(r["length_status"] == NO_SKELETON for r in rows),
        **{name: sum(bool(f[name]) for f in flags) for name in NOT_CORE_REASONS},
        "length_noted": sum(bool(r.get("length_note")) for r in rows), "length_used": len(trusted),
    }
    if not borders_checked:
        out[STOPS_AT_TILE_BORDER] = ""
    out.update(zip(("volume_um3_median", "volume_um3_p90", "volume_um3_max"), _stats(volumes)))
    lengths = [float(r["length_um"]) for r in trusted]
    out.update(zip(("length_um_median", "length_um_p90", "length_um_max"), _stats(lengths)))
    raw = [float(r["length_raw_um"]) for r in trusted]
    out.update(zip(("length_raw_um_median", "length_raw_um_p90", "length_raw_um_max"), _stats(raw)))
    out["short_object"] = sum(r.get("short_object") == "true" for r in rows)
    out["fragmented"] = sum(r.get("fragmented") == "true" for r in rows)
    for method in (METHOD_SKELETON, METHOD_CENTRE_CURVE, METHOD_WAVEFRONT):
        out[f"length_method_{method}"] = sum(r.get("length_method") == method for r in rows)
    return out


# --- README ------------------------------------------------------------------

def _column_docs(voxel: tuple[float, float, float], *, tiled: bool = True) -> dict[str, str]:
    """``tiled=False`` (``measure_volume``) leaves out which rows to use for a length: that
    names ``length_note``, and no length notes exist there."""
    vz, vy, vx = (f"{v:g}" for v in voxel)
    docs = {
        "mito_id": "Identifier of the mitochondrion. It is the smallest global label ID among its pieces, so it "
                   "traces back to the stitching work files (`objects.csv`, `id_map.csv`). IDs are not consecutive.",
        "volume_um3": "Volume of the whole mitochondrion in µm³ (voxel count × voxel volume), including any part "
                      "outside the region.",
        "length_um": "Length in µm along the centreline, tip to tip, branches included: the corrected length "
                     "(see *How length is measured*). Of the largest connected piece only (`n_pieces`). Use this "
                     "length. Empty when `length_status` is not "
                     "`measured`: `skipped_too_large` or `no_skeleton`."
                     + (" For length statistics use rows with `core` = `true`, `length_status` = `measured` and an "
                        "empty `length_note`." if tiled else ""),
        "volume_in_region_um3": "Volume of the part inside the region, in µm³.",
        "frac_in_region": "Fraction of the mitochondrion's voxels inside the region (0 to 1; 1 means entirely "
                          "inside).",
        "n_tiles": "Number of tiles the mitochondrion spans.",
        "tiles": "Names of those tiles, separated by `;`. Each name starts with the tile's box `z0-z1_y0-y1_x0-x1` "
                 "in voxels.",
        "cut_off_at_data_edge": "`true` when the mitochondrion reaches the edge of the imaged data, so part of it "
                                "may be missing and its volume and length are lower bounds.",
        "crosses_region_boundary": "`true` when it lies partly inside and partly outside the region. The outside "
                                   "part was not proofread.",
        "touches_unproofread_tile": "`true` when one of its tiles still holds automatic predictions, not "
                                    "proofread labels.",
        "length_status": "`measured`; `skipped_too_large` when the object was too large to skeletonise; or "
                         f"`no_skeleton` when every connected piece of it is under {DUST_SIZE} voxels, so the "
                         "skeletoniser ignored it (see *Objects without a skeleton*). Its volume is exact either "
                         "way. Only `measured` objects have a length.",
        "bbox_z0": "Bounding box, lowest z (voxels, inclusive).",
        "bbox_z1": "Bounding box, end z (voxels, exclusive: the box covers z0 to z1 − 1).",
        "bbox_y0": "Bounding box, lowest y (voxels, inclusive).",
        "bbox_y1": "Bounding box, end y (voxels, exclusive).",
        "bbox_x0": "Bounding box, lowest x (voxels, inclusive).",
        "bbox_x1": "Bounding box, end x (voxels, exclusive).",
        "center_z_nm": f"Centroid (mean position of all its voxels), z in nm. Voxel z is at z × {vz} nm.",
        "center_y_nm": f"Centroid, y in nm. Voxel y is at y × {vy} nm.",
        "center_x_nm": f"Centroid, x in nm. Voxel x is at x × {vx} nm.",
        "core": "`true` when the measurement can be trusted as complete: not cut off at the data edge, not "
                "crossing the region boundary, not touching an unproofread tile, no unresolved seam contacts, not "
                "stopping at a tile border, and not too small. "
                "Use core objects for statistics that need whole mitochondria: rows with `core` = `true` for "
                "volume, surface area and shape; for length, also `length_status` = `measured` and an empty "
                "`length_note`.",
        "not_core_reasons": "Why `core` is `false`, separated by `;`: `cut_off_at_data_edge`, "
                            "`crosses_region_boundary`, `touches_unproofread_tile`, `unresolved_contacts` (a seam "
                            "contact with a neighbouring piece was answered unsure or never reviewed, so the "
                            "mitochondrion may continue into it), `stops_at_tile_border`, `too_small`. Empty for core "
                            "objects.",
        "width_mean_nm": "Mean width (diameter) in nm along the centreline, tips left out: at each point, the "
                         "diameter of the largest sphere centred there that fits inside (see *How width and shape "
                         "are measured*). For an object about as long as wide it equals `width_max_nm`. On a "
                         "flattened object it is the thin dimension. The four width columns, the skeleton counts "
                         "and `tortuosity` are empty when there is no skeleton (`length_method` empty).",
        "width_median_nm": "Median width in nm along the centreline, tips left out. The most robust single width.",
        "width_min_nm": "Width in nm at the thinnest place along the centreline, tips left out: a real neck shows "
                        "here, the narrowing at a rounded tip does not. The least certain of the four.",
        "width_max_nm": "Largest width in nm along the skeleton: the diameter of the largest sphere that fits "
                        "inside.",
        "branch_points": "Number of points of the measured line where three or more branches meet. 0 for an "
                         "unbranched mitochondrion.",
        "endpoints": "Number of ends of the measured line. 2 for an unbranched mitochondrion, 0 for a closed ring, 1 for a "
                     "ring with one tail.",
        "longest_path_um": "Length in µm of the main path: the longest path through the skeleton, from one tip "
                           "to another, corrected in the same way as `length_um`. Equal to `length_um` when "
                           "there are no branches. The numerator of `tortuosity`.",
        "end_to_end_um": "Straight-line distance in µm between the two ends of the main path, tip to tip (an "
                         "end at the data edge stays where the skeleton stops). Empty for a closed ring, which has no ends.",
        "tortuosity": "`longest_path_um` ÷ `end_to_end_um`: 1 for a straight mitochondrion, larger the "
                      "more its main path curves. Side branches do not count. For `centre_curve` objects it is "
                      "the length of the curve ÷ the distance between its two tips (straight test objects "
                      "that short read 1.00 to 1.01). Empty for a closed ring.",
        "surface_area_um2": "Surface area in µm² (see *How width and shape are measured*). Empty when "
                            "`length_status` is `skipped_too_large`.",
        "sphericity": "How close the shape is to a sphere: 1 for a sphere, about 0.6 for a rod five times longer "
                      "than wide, never above 1. Computed from `surface_volume_um3` and `surface_area_um2` (the "
                      "volume and area of one surface), as π^(1/3) × (6 × `surface_volume_um3`)^(2/3) ÷ "
                      "`surface_area_um2`, **not** from `volume_um3`: recomputing it from `volume_um3` will not "
                      "reproduce this column, and for small objects can give a value above 1.",
        "short_object": f"`true` when `length_um` is below {SHORT_OBJECT_ASPECT:g} times `width_max_nm`: "
                        "the object is about as wide as it is long, so its length is closer to a diameter "
                        "and its `tortuosity` says little (see *How length is measured*). Prefer volume and "
                        "`width_max_nm` for these. Does not affect `core`. Empty when there is no skeleton.",
        "length_method": "How `length_um` was measured: `skeleton` (along the smoothed skeleton, ends "
                         "carried to the tips), `centre_curve` (a very short unbranched mitochondrion, measured "
                         "along the curve through the centres of its cross-sections) or `wavefront` (a closed ring, "
                         "or a mitochondrion whose skeleton line turned back, missed an end or left the object: "
                         "measured along a line that advances from one far end to the other). The exact rule is under "
                         "*How length is measured*. Empty exactly when `length_status` is not `measured`: "
                         "`skipped_too_large`, or `no_skeleton` (see *Objects without a skeleton*). Does not "
                         "affect `core`.",
        "surface_volume_um3": "Volume in µm³ enclosed by the surface whose area is `surface_area_um2`: the "
                              "volume `sphericity` is computed from. It is close to `volume_um3` but not equal "
                              "(within about 1 % from 10,000 voxels up; for objects of a few hundred voxels "
                              "up to about 17 % lower or 8 % higher). For the mitochondrion's volume use `volume_um3`, the voxel "
                              "count. Empty exactly when `surface_area_um2` is empty.",
        "n_pieces": "Number of connected pieces (voxels that share a face, edge or corner). Above 1 the lengths, "
                    "widths, `branch_points`, `endpoints`, `end_to_end_um`, `tortuosity`, `surface_area_um2`, "
                    "`surface_volume_um3` and `sphericity` describe the largest piece only. `volume_um3`, "
                    "`frac_in_region`, the box, the centroid and `core` are always of the whole object. Empty when "
                    "`length_status` is `skipped_too_large`.",
        "outside_largest_frac": "Share of the object's voxels outside its largest piece (0 to 1; 0 for one piece): "
                                "how much of it those columns leave out.",
        "fragmented": f"`true` when `outside_largest_frac` is {FRAGMENTED_SHARE:g} or more. Look at such an object before "
                      "using its length: it can be two mitochondria under one ID. Does not affect `core`.",
        "stops_at_tile_border": "`true` when the mitochondrion ends exactly on the border between two tiles, with "
                                "nothing of it on the other side, over at least one of its labels there. It was "
                                "probably cut by the tile border, so its volume, area and length are those of a "
                                "piece. In most cases the neighbouring tile has no label at that place.",
        "too_small": "`true` when it has fewer voxels than the minimum set for this delivery (see *Known limits*). "
                     "Always `false` when no minimum was set.",
        "length_note": "A reviewer's doubt about `length_um`: `too_short`, `too_long` or `uncertain`. Empty when "
                       "there is none. The value itself is unchanged; objects with a note are left out of the "
                       "length statistics in `summary.csv`. Does not affect `core`, the volume or "
                       "`length_status`.",
        "length_note_reason": "The reviewer's reason for `length_note`, in their words.",
        "length_raw_um": "Raw cable length in µm: the sum of the skeleton's edge lengths, with no smoothing and "
                         "no end correction. This is what `length_um` held in earlier deliveries. Kept only for "
                         "comparison with them; it reads long (how much on this dataset is under *How length is "
                         "measured*). Empty when `length_status` is not "
                         "`measured`.",
        "longest_path_raw_um": "Raw length in µm of the main path, as `longest_path_um` held in earlier "
                               "deliveries. Runs long like `length_raw_um`; kept only for comparison.",
    }
    return docs


SUMMARY_DOCS = {
    "objects": "number of mitochondria",
    "multi_tile": "how many span two or more tiles",
    "length_measured": "how many have a measured length (`length_status` = `measured`); the length "
                       "statistics are over these, without the ones that have a `length_note`",
    "length_skipped_too_large": "how many were too large to skeletonise",
    "cut_off_at_data_edge": "how many are cut off at the data edge",
    "crosses_region_boundary": "how many cross the region boundary",
    "touches_unproofread_tile": "how many touch an unproofread tile",
    "unresolved_contacts": "how many have an unresolved seam contact",
    "volume_um3_median": "median volume (µm³)",
    "volume_um3_p90": "90th percentile of volume (µm³; linear interpolation)",
    "volume_um3_max": "largest volume (µm³)",
    "length_um_median": "median `length_um` (µm), over measured lengths without a `length_note`",
    "length_um_p90": "90th percentile of `length_um` (µm), over the same lengths",
    "length_um_max": "largest `length_um` (µm), over the same lengths",
    "length_raw_um_median": "median `length_raw_um` (µm), over the same lengths; for comparison with earlier "
                            "deliveries only",
    "length_raw_um_p90": "90th percentile of `length_raw_um` (µm)",
    "length_raw_um_max": "largest `length_raw_um` (µm)",
    "short_object": "how many are flagged `short_object` (about as wide as long)",
    "length_method_skeleton": "how many have `length_method` = `skeleton`",
    "length_method_centre_curve": "how many have `length_method` = `centre_curve`",
    "length_method_wavefront": "how many have `length_method` = `wavefront`",
    "fragmented": f"how many have {FRAGMENTED_SHARE:.0%} or more of their voxels outside their largest piece (`fragmented`)",
    "length_no_skeleton": "how many have no skeleton (`length_status` = `no_skeleton`): every piece under "
                          f"{DUST_SIZE} voxels, so no length",
    "stops_at_tile_border": "how many stop at a tile border (empty, not 0, when the input is one volume and "
                            "there were no borders to check)",
    "too_small": "how many are under the minimum size set for this delivery (0 when none was set)",
    "length_noted": "how many have a `length_note`",
    "length_used": "how many lengths the `length_um_*` and `length_raw_um_*` statistics are over: "
                   "`length_measured` without the ones that have a `length_note`",
}
EXCLUDED_DOCS = {
    "mito_id": "the excluded object",
    "excluded_global_ids": "the reviewer-listed global label IDs that caused the exclusion, separated by `;`",
    "n_tiles": "number of tiles it spans",
    "tiles": "those tiles, separated by `;`",
    "volume_um3": "its volume in µm³",
    "reaches_region": "`true` if it reaches into the region (otherwise it would not have been listed anyway)",
}


def _counts_line(counts: dict[str, int]) -> str:
    return ", ".join(f"{counts[k]:,} {k}" for k in ("yes", "no", "unsure", "undecided"))


# README sections shared with measure_volume (annotation.volume_measure), so
# the two deliveries describe their identical columns in the same words.

def readme_files_lines(mito_text: str) -> list[str]:
    return [
        "## What is here",
        "",
        "| File | Contents |",
        "|------|----------|",
        f"| `mitochondria.csv` | {mito_text} |",
        "| `summary.csv` | Counts and volume/length statistics, for all mitochondria and for core ones. |",
        "| `excluded.csv` | Objects left out because reviewers judged them not to be mitochondria. |",
        "| `README.md` | This file. |",
        "",
    ]


def raw_length_excess(rows: list[dict]) -> tuple[float, float, float] | None:
    """How much longer ``length_raw_um`` is than ``length_um`` in this delivery, in percent:
    ``(median, 10th percentile, 90th percentile)`` over measured objects with a positive
    ``length_um``. ``None`` when there are none."""
    excess = [100.0 * (float(r["length_raw_um"]) / float(r["length_um"]) - 1.0) for r in rows
              if r["length_status"] == MEASURED and r["length_um"] and float(r["length_um"]) > 0]
    if not excess:
        return None
    return float(np.median(excess)), float(np.percentile(excess, 10)), float(np.percentile(excess, 90))


def _percent_range(low: float, high: float) -> str:
    return f"{low:.0f}-{high:.0f} %" if low >= 0 else f"{low:.0f} to {high:.0f} %"


def raw_length_sentence(excess: tuple[float, float, float] | None) -> str:
    """The README's statement of how long the raw length reads, from ``raw_length_excess``."""
    if excess is None:
        return ("`length_raw_um` is kept only for comparison with earlier deliveries; no object in this delivery "
                "has a measured length to compare it on.")
    median, low, high = excess
    return (f"`length_raw_um` is kept only for comparison with earlier deliveries; on this dataset it reads a "
            f"median {median:.0f} % longer than `length_um` (most objects {_percent_range(low, high)}: the 10th "
            "to 90th percentile over objects with a measured length above 0).")


def readme_changes_lines(excess: tuple[float, float, float] | None = None, *, tiled: bool = True) -> list[str]:
    """``tiled=False`` (``measure_volume``) says that format 7's additions do not apply there."""
    how_long = ("which reads long" if excess is None else
                f"which on this dataset reads a median {excess[0]:.0f} % longer than the corrected length")
    format_7 = [
        "- **Fewer objects can be `core`.** There are two new reasons not to be, each also a `true`/`false` column "
        "and a `summary.csv` metric: `stops_at_tile_border` (the mitochondrion ends exactly on the border between "
        "two tiles, so it was probably cut there) and `too_small` (under the minimum size, when one was set). "
        "These objects are still listed. Statistics over core objects can differ from format 6 for this reason "
        "alone.",
        "- **New columns `length_note` and `length_note_reason`**: a reviewer's doubt about a length. Objects "
        "with a note keep their `length_um` but are left out of the `length_um_*` and `length_raw_um_*` "
        "statistics in `summary.csv`.",
        "- `summary.csv` also counts the noted lengths (`length_noted`) and the lengths its statistics are over "
        "(`length_used`). The four new columns come before the raw lengths, the four new metrics at the end.",
    ] if tiled else [
        "- **New columns that do not apply here:** `stops_at_tile_border`, `too_small`, `length_note` and "
        "`length_note_reason`, before the raw lengths. They only keep the files in line with deliveries stitched "
        "from tiles (see *Constant columns*). `core` did not change.",
        "- New `summary.csv` metrics, at the end: `stops_at_tile_border`, `too_small`, `length_noted` and "
        "`length_used`.",
    ]
    return [
        "## Changes from the previous delivery",
        "",
        f"This is delivery format {DELIVERY_FORMAT_VERSION} (measurement method `morphology/{OLDEST_METHOD}`).",
        "",
        "- **No measurement changed.** Every volume, length, width and area is as in format 6.",
        *format_7,
        "",
        "In format 6:",
        "",
        "- **Lengths changed for some mitochondria. Do not mix `length_um` with earlier deliveries.** In wide or "
        "flat mitochondria the ends of the measured line could turn back and count a stretch twice, the line could "
        "cross a gap outside the mitochondrion, and a closed ring could be counted up to 1.6 times round. The line "
        "now stays inside, runs once from end to end, and goes once round a ring (see *How length is measured*). "
        "On one real tile (1,010 objects of 2,000 to 400,000 voxels clear of its edge) 67 changed by more than "
        "2 %, 53 of them shorter; the median length did not change by more than 0.2 % and the total fell by 1.6 %. "
        "`longest_path_um`, `end_to_end_um`, `tortuosity`, `branch_points`, `endpoints` and the mean, median and "
        "minimum widths of the same objects changed with the line.",
        "- **Only the largest connected piece is measured.** Lengths (raw ones too), widths, skeleton counts, surface "
        "area, `surface_volume_um3` and `sphericity` used to include disconnected scraps. The new columns "
        "`n_pieces`, `outside_largest_frac` and `fragmented`, before the raw lengths, say what is left out. "
        "`volume_um3`, `frac_in_region`, boxes, centroids, contacts and `core` are of the whole object, as before.",
        "- `length_method` can now be `wavefront`. A closed ring has no `end_to_end_um` and no `tortuosity`.",
        "- For an object in one piece, `surface_area_um2`, `surface_volume_um3`, `sphericity`, `width_max_nm` and "
        "`length_raw_um` did not change.",
        "- New `summary.csv` metrics, at the end: `length_method_wavefront` and `fragmented`.",
        "",
        "In format 5:",
        "",
        "- **`width_mean_nm`, `width_median_nm` and `width_min_nm` changed. Do not use their values from earlier "
        "deliveries.** They were wrong for short, round objects: only points near the surface were left after "
        "the tips were taken off, so a 300 nm sphere read a mean of about 140 nm. They are now measured along "
        "the corrected centreline between the tips, and an object with nothing between its tips has one width, "
        "its largest inscribed diameter (see *How width and shape are measured*). "
        "On one real tile (1,030 objects of 500 to 250,000 voxels clear of its edge) `width_mean_nm` rose by "
        "a median 126 % for objects shorter than 1.5 times their largest width, 21 % at 1.5 to 2.5 times, 8 % "
        "at 2.5 to 4 times and 3 % for longer ones. "
        "Anything computed from these three columns has to be computed again.",
        "- `width_max_nm`, lengths, paths, `tortuosity`, counts, surface area, sphericity, flags, `core`, boxes, "
        "centroids and volumes did not change in format 5. No column was added, removed or moved.",
        "",
        "In format 4:",
        "",
        f"- **Objects without a skeleton have `length_status` = `no_skeleton`.** A mitochondrion all of whose "
        f"pieces are under {DUST_SIZE} voxels gets no skeleton (see *Objects without a skeleton*). Format 3 "
        "listed it as `measured` with `length_um` and `length_raw_um` 0; now both are empty and it no longer "
        "counts in `length_measured` or the `length_um_*` and `length_raw_um_*` statistics, which are therefore "
        "over objects with a real length. The new `summary.csv` metric `length_no_skeleton` counts them. "
        "**If you filtered on `length_status` = `measured` to mean every valid object** (for example for volume "
        "statistics), that filter now leaves these objects out: filter on `length_status` != "
        "`skipped_too_large`, or not on `length_status` at all, to keep them. Nothing else about them changed.",
        "",
        "In format 3:",
        "",
        "- **Surface area and sphericity changed.** `surface_area_um2` is now measured on a surface smoothed "
        "by the same physical width along every axis and cut so that it keeps the object's voxel volume (see "
        "*How width and shape are measured*). Before, the smoothing was one voxel (30 nm along Z, 8 nm along X "
        "and Y), which shrank small objects: their area read low and their sphericity could exceed 1. "
        "Estimated on test objects, not on this dataset: objects under about 2,000 voxels now have a median "
        "5-13 % larger `surface_area_um2` and a lower `sphericity` (by about 0.1, and none above 1); objects "
        "of 2,000-10,000 voxels change by about 1 %; larger ones have 1-2 % less area and sphericity higher "
        "by under 0.01.",
        "- **New column `surface_volume_um3`**, before the raw lengths: the volume enclosed by that surface, "
        "from which `sphericity` is now computed. `volume_um3` is unchanged and is still the volume to use.",
        "- Lengths, widths, paths, `tortuosity`, flags, `core`, boxes, centroids and volumes did not change. "
        "(That is about format 3 only: three of the width columns changed later, in format 5.)",
        "",
        "In format 2:",
        "",
        "- **Lengths were corrected, and became shorter.** `length_um` and `longest_path_um` hold the corrected "
        "lengths (skeleton smoothed, ends carried to the tips; see *How length is measured*). Format 1 "
        f"deliveries put the raw cable length in these columns, {how_long}, so the same mitochondrion has "
        "a shorter `length_um` from format 2 on.",
        "- The raw lengths are given, at the end of each row, as `length_raw_um` and "
        "`longest_path_raw_um`, for comparison with earlier deliveries. The columns `length_smoothed_um` and "
        "`longest_path_smoothed_um` are gone: their values are `length_um` and `longest_path_um`.",
        "- In `summary.csv`, `length_um_median`, `length_um_p90` and `length_um_max` describe the corrected "
        "length; the raw statistics are `length_raw_um_median`, `length_raw_um_p90` and `length_raw_um_max` "
        "(in place of `length_smoothed_um_*`).",
        "",
    ]


def readme_units_lines(voxel, box_coordinates: str) -> list[str]:
    vz, vy, vx = (f"{v:g}" for v in voxel)
    return [
        "## Units and coordinates",
        "",
        f"- Voxel size: **{vz} × {vy} × {vx} nm (Z, Y, X)**. One voxel is {voxel[0] * voxel[1] * voxel[2]:g} nm³.",
        "- Volumes are in µm³, lengths in µm, centroids in nm.",
        f"- Bounding boxes are in voxels in {box_coordinates}, Z, Y, X order. Lower bounds are inclusive and upper "
        "bounds exclusive.",
        f"- A voxel at index (z, y, x) sits at (z × {vz}, y × {vy}, x × {vx}) nm, so dividing a centroid by the "
        "voxel size gives its position in voxels.",
        "- `true`/`false` columns are text. Lists inside a cell are separated by `;`.",
        "",
    ]


def readme_tables_lines(column_docs: dict[str, str], excluded_intro: str,
                        excluded_docs: dict[str, str] = EXCLUDED_DOCS) -> list[str]:
    return [
        "## Columns of `mitochondria.csv`",
        "",
        "| Column | Meaning |",
        "|--------|---------|",
        *[f"| `{name}` | {text} |" for name, text in column_docs.items()],
        "",
        "## `summary.csv`",
        "",
        "Columns `metric`, `all` (every row of `mitochondria.csv`) and `core` (only rows with `core` = `true`). "
        "Metrics:",
        "",
        *[f"- `{name}`: {text}" for name, text in SUMMARY_DOCS.items()],
        "",
        "## `excluded.csv`",
        "",
        excluded_intro,
        "",
        *[f"- `{name}`: {text}" for name, text in excluded_docs.items()],
        "",
    ]


def readme_length_lines(crop_sentence: str, max_crop_voxels: int,
                        teasar_const_nm: float = TEASAR_CONST_NM,
                        excess: tuple[float, float, float] | None = None) -> list[str]:
    """``excess`` is ``raw_length_excess`` of the delivered rows."""
    changed = [] if teasar_const_nm == TEASAR_CONST_NM else [
        f"**This run used TEASAR const {teasar_const_nm:g} nm instead of the lab's {TEASAR_CONST_NM:g} nm.** A "
        "lower value skeletonises shorter side arms (an arm is found once it is longer, from the main axis to "
        "its tip, than about const plus one tube radius), so `length_um`, `length_raw_um`, `branch_points` "
        f"and `endpoints` are not comparable with a run at {TEASAR_CONST_NM:g} nm.",
        "",
    ]
    return [
        "## How length is measured",
        "",
        "**Use `length_um`.** On test shapes of known length it is within about 3 %, up to 5-6 % short on "
        "tight bends or rough shapes. " + raw_length_sentence(excess),
        "",
        "Each mitochondrion is turned into a one-voxel-wide centreline skeleton with the TEASAR algorithm, "
        "using the kimimaro library with the lab's parameters (the same code and parameters mitoCollab "
        "uses for single volumes; TEASAR scale 1.5, const 500 nm unless stated below). The voxel size above is "
        "passed in, so the skeleton is in nm. `length_um` is the **cable length** of that skeleton after "
        "correcting it (below): the sum of the lengths of all its edges, so branches count. Pieces smaller than "
        f"{DUST_SIZE} voxels are ignored by the skeletoniser, so a very small mitochondrion can have no "
        "length (*Objects without a skeleton*, below).",
        "",
        "A mitochondrion that is cut off at the edge of the imaged data is skeletonised like any other. The "
        "skeletoniser would otherwise treat the cut as a joint to a neighbouring block and start the skeleton "
        "there, which left part of such an object without a path: before this was changed (method version "
        "`morphology/6`), the length of cut-off mitochondria was a median 22 % shorter on one test tile, and "
        "in the worst cases under half. Their length is still only that of the visible part, and they are not "
        "`core`.",
        "",
        *changed,
        f"{crop_sentence} Objects whose box would exceed "
        f"{max_crop_voxels:,} voxels are not skeletonised (`length_status` = `skipped_too_large`); their "
        "volume, box and centroid are still exact.",
        "",
        "**Why the raw length runs long.** `length_raw_um` is the cable length of the skeleton as the "
        "skeletoniser makes it, which is what `length_um` held in earlier deliveries. A skeleton is a chain "
        "of voxel centres, so the raw length runs long wherever the true centreline is not a straight row of "
        "voxels: it hops between neighbouring rows and climbs slanted or curved stretches in voxel steps. On "
        "test tubes of known length it reads 6 to 40 % long, least for objects running along Z and most for "
        "slanted, curved or rough ones. `length_um` is the length of the same skeleton after each "
        f"branch is smoothed along its path (moving average over {SMOOTH_WINDOW_NM:g} nm, applied "
        f"{SMOOTH_PASSES} times; branch points do not move). On the same test tubes it is within "
        "about 3 % for straight, slanted and gently curved shapes, up to 5 % off on very rough ones, and 2 to "
        "6 % short on bends tighter than about 2.5 tube radii, and its ends are corrected (next paragraph).",
        "",
        "**Ends.** A skeleton does not stop at the tip of a mitochondrion: it bends away from the axis inside "
        "the rounded end and stops at the surface beside the tip, a little early. For `length_um`, "
        f"`longest_path_um` and `end_to_end_um`, the last stretch of each end (from about "
        f"{END_TRIM_FACTOR:g} radii before the end, plus {END_DIRECTION_NM:g} nm or one radius) is replaced by "
        "the mitochondrion's own centreline: starting from the centre of a cross-section, it is followed in "
        "small steps from cross-section centre to cross-section centre, round any bend, to the surface. These "
        "are therefore tip-to-tip measures, and a straight mitochondrion has a `tortuosity` of 1.00 to 1.03. "
        "Without this, test objects lying along Z read 2 to 9 % short on average and straight ones had a "
        "tortuosity of 1.02 to 1.10. An end at the edge of the imaged data is not extended: the mitochondrion "
        "is cut off there (`cut_off_at_data_edge`). Along Z no end can be placed more finely than one section, "
        "so the length of a mitochondrion lying along Z is known to about one Z voxel, whatever its length. "
        "`length_raw_um` and `longest_path_raw_um` are not changed by any of this.",
        "",
        "**Skeleton or centre curve (`length_method`).** A very short mitochondrion has no room for two such "
        "end stretches, and its skeleton is mostly a diagonal from one side to the other. It is measured "
        "without the skeleton instead, and `length_method` says which was used. `centre_curve` is used when "
        "all of this holds:",
        "",
        "1. the skeleton is a single unbranched path with two ends;",
        f"2. after setting aside {END_TRIM_FACTOR:g} radii of path at each end, less path is left between them "
        f"than {END_DIRECTION_NM:g} nm or the largest radius, whichever is larger (the radius of an end is the "
        "largest inscribed radius along its stretch). In round numbers: the smoothed skeleton is shorter than "
        f"2.5 times the largest width, or than 4 radii + {END_DIRECTION_NM:g} nm when the radius is under "
        f"{END_DIRECTION_NM:g} nm;",
        "3. neither end is at the edge of the imaged data.",
        "",
        "The curve starts at the centre of the cross-section through the centre of mass, across the direction "
        "in which the mitochondrion is longest, and follows the cross-section centres both ways to the "
        "surface, round any bend. `length_um` and `longest_path_um` are the length of that "
        "curve, `end_to_end_um` the distance between its two tips and `tortuosity` their ratio. Every other "
        "mitochondrion starts from its skeleton. `summary.csv` counts the methods. On short bent test shapes (1.5 to 4 widths long, bent by 30 to 120 "
        "degrees) both methods together read 2 % short on average, and 6 % short at a sharp 90 degree corner.",
        "",
        "**When another line is used (`wavefront`).** In a wide or flat body the ends of the skeleton line can "
        "turn back into the part they came from. Such a mitochondrion is measured differently: every voxel gets its "
        "distance, inside the mitochondrion, from its two farthest ends, and the line runs through the centres of the "
        "voxels at equal places between them, so it only advances. It is used when",
        "",
        f"1. the skeleton line, without side branches, is more than {WAVEFRONT_TOLERANCE:.0%} longer than it, or as "
        "much shorter and missing one of the two far ends;",
        "2. the skeleton line leaves the mitochondrion and cannot be led round the gap inside it; or",
        "3. the mitochondrion is a closed ring: the line goes once round (and along one tail, if there is one).",
        "",
        f"A `centre_curve` is replaced only when it leaves the mitochondrion or is more than {LONGEST_FACTOR:g} times the "
        "longest shortest path inside it. In a branched mitochondrion an end that runs into another part is drawn "
        "again within its own part. Real hooks and C shapes keep their length: on test hooks bent by 90 to 270 "
        "degrees the average length changed by under 0.5 %. The least certain are broad bodies with side lobes, where "
        "no single line is the length.",
        "",
        "**Several pieces.** Only the largest connected piece is measured; `n_pieces`, `outside_largest_frac` and "
        "`fragmented` say what that leaves out.",
        "",
        "**Short objects.** A skeleton length means little for an object that is about as wide as it is long. "
        f"`short_object` is `true` when `length_um` is below {SHORT_OBJECT_ASPECT:g} times "
        "`width_max_nm`. Such an object is measured along its centre curve (above): a diameter more than a "
        "length, and for a nearly round object the longest direction is arbitrary. On "
        "test capsules and near-spheres of known size, "
        "`length_um` of flagged objects was within 10 % of the true size in all 159 cases (1.4 % on "
        "average), and of unflagged ones within 5 % in all 369; `length_raw_um` read 15 to 40 % long on the "
        "same objects.",
        "",
        f"**Objects without a skeleton.** The skeletoniser ignores every connected piece under {DUST_SIZE} "
        "voxels. A mitochondrion all of whose pieces are that small (a tiny object, or a few small fragments "
        "that make up one object) gets no skeleton and has `length_status` = `no_skeleton`: `length_um`, "
        "`length_raw_um`, `length_method`, `short_object`, the widths, the skeleton counts, `longest_path_um`, "
        "`end_to_end_um` and `tortuosity` are empty; its volume, surface area, sphericity, box and centroid are "
        "measured as usual. Such objects are left out of the length statistics of `summary.csv` (they are not "
        "in `length_measured`) and counted in `length_no_skeleton`. They are still mitochondria: keep them "
        "for counts and volume statistics (filter on `length_status` != `skipped_too_large`, not on "
        "`length_status` = `measured`).",
        "",
        "## How width and shape are measured",
        "",
        "These columns come from the same line as the length, and from the voxels of the largest piece. They are empty "
        "for objects that were too large to skeletonise.",
        "",
        "- **Width** at a point is the diameter of the largest sphere centred there that fits inside the "
        "mitochondrion: twice the Euclidean distance to the nearest voxel outside it, using the true voxel size on "
        "each axis. It is not the radius the skeletoniser reports (which can be off by up to 50 %). The points are "
        "those of the centreline that `length_um` is measured on (smoothed, ends carried to the tips), each moved "
        "square to it onto the middle of the object.",
        f"  - *Tips are left out.* A point is in a tip when its sphere, enlarged {END_CAP_FACTOR:g} times, reaches the "
        "end of the centreline: there the sphere is limited by the end, not by the sides. The mean and median are "
        "over the rest, the body, weighted by length along it; the minimum is the thinnest place of the body, "
        "so a real neck shows and a rounded tip does not.",
        "  - *Short objects.* A sphere, or anything else with no body between its tips, has mean = median = "
        "minimum = `width_max_nm`, the largest inscribed diameter. When the body is shorter than half of "
        "`width_max_nm`, the three move gradually toward it, so nothing jumps between short and long objects.",
        "  - *Flattened objects.* The largest sphere touches the two flat sides, so every width is the thin "
        "dimension, not the broad one.",
        "  - *Branches* all count; the free end of each is a tip. Only the largest connected piece is measured.",
        "  - *Data edge.* Where the object is cut off, the cut limits the sphere as a tip does, so the last stretch "
        "before it (about 0.6 widths) is left out too.",
        "  - *Accuracy.* On test objects of one known width of 200 nm or more, at 30 × 8 × 8 nm, the mean and "
        "median are within 1 % on average and 5 % at worst, the minimum within 10 %; at 150 nm (5 Z planes) within "
        "10 % at worst. A slab lying flat in XY can read up to one plane (30 nm) thick or thin. On pointed ends the "
        "minimum is uncertain by 30 % or more.",
        "- **Branch points and endpoints** are counted on the line `length_um` is measured on. Short side spurs made by the "
        "skeletoniser on bumpy surfaces count too, so treat small counts on thick objects with care.",
        "- **Tortuosity** is the corrected length of the main path (`longest_path_um`, the longest path "
        "through the skeleton) divided by the straight-line distance between its two ends. Side branches are "
        "left out, and the corrected length is used because the raw one runs long even on a straight object. For mitochondria "
        "measured along their centre curve (`length_method`) it is that curve over the distance between its "
        "tips.",
        f"- **Surface area** is the area of a triangle mesh (marching cubes) around the voxels after smoothing "
        f"them with a Gaussian of {SURFACE_SIGMA_NM:g} nm, the same physical width along every axis. The mesh is "
        "cut at the level that keeps the object's voxel count inside it, so smoothing does not shrink the "
        "object. Without smoothing, voxel steps inflate the area by about 10-15 % on average. On test spheres, capsules and "
        "spheroids the area is within about 1 % on average from 2,000 voxels up (each within 4 %); objects of a "
        "few hundred voxels read a few percent low on average (about 7 % at 200 voxels), because so few "
        "voxels cannot pin down a curved surface.",
        "- **Sphericity** is π^(1/3) × (6 × `surface_volume_um3`)^(2/3) ÷ `surface_area_um2`, where "
        "`surface_volume_um3` is the volume enclosed by that same mesh. Using the volume and area of one surface "
        "is what keeps sphericity at or below 1. It is **not** computed from `volume_um3`: recomputing it from "
        "`volume_um3` will not reproduce the column. `volume_um3` is still the voxel-count volume and is the "
        "one to use for volume.",
        "- For a mitochondrion that is cut off at the data edge, all of these describe only the part inside "
        "the data, closed off at the cut.",
        "",
    ]


def readme_viewer_lines(export: dict | None) -> list[str]:
    """How to look at the stitched objects; ``export`` is ``export_run.json``
    from ``stitch_export`` when a layer was written."""
    lines = [
        "## Viewing in Neuroglancer",
        "",
        "`stitch_export` writes the stitched segmentation as a Neuroglancer precomputed layer (uint64). Each "
        "segment ID in it is a `mito_id` from `mitochondria.csv`, and its voxel coordinates are the dataset's, "
        "so a bounding box or centroid above can be typed into Neuroglancer as is (centroids divided by the "
        "voxel size).",
        "",
    ]
    if export and export.get("ids") == "object":
        vz, vy, vx = (f"{v:g}" for v in export["voxel_size_zyx_nm"])
        lines += [f"A layer was written to `{export['layer']}` on {export.get('finished_at', 'an unknown date')} "
                  f"(resolution {vz} × {vy} × {vx} nm Z, Y, X"
                  + ("; only objects reaching into the region" if export.get("region_only") else "; every object")
                  + "). It is not part of this folder; if stitching was rerun since, export it again.", ""]
    else:
        lines += ["No such layer had been written when this delivery was made.", ""]
    return lines


def readme_length_status_lines(s_all: dict) -> list[str]:
    """The *Known limits* lines on objects without a length, shared with measure_volume."""
    return [
        f"- **Too large to skeletonise:** {s_all['length_skipped_too_large']:,} listed (see `length_status`); "
        "their lengths are missing, not zero.",
        f"- **No skeleton:** {s_all['length_no_skeleton']:,} listed with `length_status` = `no_skeleton` (every "
        f"piece under {DUST_SIZE} voxels); their lengths are empty, not zero, and they are left out of the length "
        "statistics.",
    ]


def build_readme(ctx: dict) -> str:
    voxel = ctx["voxel"]
    stats: DecisionStats = ctx["decisions"]
    s_all, s_core = ctx["summary_all"], ctx["summary_core"]
    lines = [
        "# Mitochondria: stitched measurements",
        "",
        f"Generated {ctx['generated_at']} from the stitching work directory `{ctx['work']}`.",
        "",
        *readme_files_lines("One row per mitochondrion that reaches into the region (exclusions removed)."),
        f"In short: **{s_all['objects']:,} mitochondria**, of which **{s_core['objects']:,} are core** "
        f"(complete and fully proofread; see `core`). {s_all['multi_tile']:,} span more than one tile. "
        f"{ctx['excluded_count']:,} object(s) were excluded.",
        "",
        "**Which rows to use:**",
        "",
        "- **Volume, surface area and shape:** rows with `core` = `true`.",
        "- **Length:** rows with `core` = `true`, `length_status` = `measured` and an empty `length_note`.",
        "",
        *readme_changes_lines(ctx["raw_excess"]),
        "## Scope: region only",
        "",
        "Annotators proofread mitochondria only inside the region (a mask of roughly one cell in each tile). "
        "Labels outside it are unverified automatic predictions and may be inaccurate. So this delivery lists "
        "only mitochondria that reach into the region. A mitochondrion that is partly outside is still listed "
        "whole (its volume and length include the outside part), and is flagged `crosses_region_boundary`; "
        "`volume_in_region_um3` and `frac_in_region` give the inside share.",
        "",
        *readme_units_lines(voxel, "the coordinates of the whole dataset (the same coordinates as the tile names)"),
        *readme_tables_lines(_column_docs(voxel),
                             "Reviewers listed global label IDs that are not mitochondria. Each listed ID removes "
                             "the whole stitched object it belongs to. Columns:"),
        *readme_length_lines(f"A stitched mitochondrion is skeletonised once, as one piece, from a box around all "
                             f"of it (padded by {CROP_PAD} voxels), so the path across tile seams counts.",
                             ctx["max_crop_voxels"], float(ctx["run"].get("teasar_const_nm", TEASAR_CONST_NM)),
                             ctx["raw_excess"]),
        "## How stitching works",
        "",
        "The data arrive as tiles that were segmented one at a time, so a mitochondrion crossing a tile "
        "boundary appears as separate labels in each tile. Stitching rejoins them:",
        "",
        "1. Every label in every tile gets a unique global ID.",
        "2. At each shared tile face (seam), labels that touch across the face are listed as candidate pairs, "
        "with how much they overlap.",
        "3. Each candidate pair is decided yes (same mitochondrion), no, or unsure.",
        "4. Labels are joined through yes decisions only. A mitochondrion can span many tiles.",
        "5. Each joined object is measured as a whole.",
        "",
        *readme_viewer_lines(ctx.get("export")),
        "## How seam decisions were made",
        "",
    ]
    if stats.auto_rules:
        lines += [
            f"- **Automatic acceptance.** {stats.auto_accepted:,} clear-cut pairs were accepted by rule "
            f"(`{'`, `'.join(stats.auto_rules)}`): each label touches only the other across that seam, at "
            "least the given fraction of each label's face area is in contact, and the contact is at least "
            "the given number of voxels.",
        ]
    else:
        lines += ["- No automatic acceptance was used."]
    for check in stats.spot_checks:
        reviewers = f" ({', '.join(check['reviewers'])})" if check["reviewers"] else ""
        lines += [f"- **Spot check.** A reviewer{reviewers} judged a random sample of {check['checked']:,} "
                  f"auto-accepted pairs blind, without seeing the rule's answer: {check['agreed']:,} of "
                  f"{check['checked']:,} agreed (`{check['file']}`)."]
    if not stats.spot_checks and stats.auto_rules:
        lines += ["- No spot check of the automatic rule was supplied with this delivery."]
    human = stats.decided - stats.auto_accepted
    lines += [
        f"- **Human review.** {human:,} pair(s) were decided by reviewers on an offline review page that shows "
        "each pair on the electron microscopy images.",
    ]
    carry = ctx.get("carry")
    if carry:
        lines += [
            f"- **Carried over from an earlier run.** {carry['kept']:,} of the reviewed decisions were made on an "
            f"earlier stitching run (`{carry['old_work']}`) and carried over, because for each of them both "
            "tiles, both labels (same voxel count) and their contact across the seam were unchanged"
            + (f" ({carry['carried'] - carry['kept']:,} more were carried and then changed by a reviewer)"
               if carry["carried"] != carry["kept"] else "")
            + f". {carry['invalidated']:,} earlier decision(s) no longer applied, because a tile or label had "
            "changed, and those pairs were reviewed again.",
        ]
    lines += [
        f"- **All candidate pairs** (from `decisions_resolved.csv`): {_counts_line(stats.counts)}.",
    ]
    if stats.in_region is not None:
        lines += [f"- **Pairs with a label in the region:** {_counts_line(stats.in_region)}. Pairs entirely "
                  "outside the region were not reviewed and stay unjoined."]
    lines += [
        "- Unsure and undecided pairs never join. If one touches a listed mitochondrion it is flagged "
        "`unresolved_contacts` and the mitochondrion is not core.",
        "",
        "## Known limits",
        "",
        "- **Data edges.** Any tile face with no neighbouring tile counts as the edge of the data: the outer "
        "boundary, missing grid positions, and both faces of a missing slab of tiles (in this dataset the z "
        "range 864-1120 is missing entirely). Mitochondria touching them are flagged `cut_off_at_data_edge`.",
        f"- **Unproofread tiles.** {len(ctx['unproofread'])} tile(s) still hold automatic predictions"
        + (": " + ", ".join(f"`{t}`" for t in ctx["unproofread"]) if ctx["unproofread"] else "")
        + ". Mitochondria touching them are flagged `touches_unproofread_tile`.",
        "- **Outside the region** labels are unverified; see *Scope*.",
        f"- **Tile borders.** {s_all[STOPS_AT_TILE_BORDER]:,} listed mitochondria stop exactly at the border between "
        "two tiles, on at least one voxel, with nothing joined on the other side (`stops_at_tile_border`). They "
        "are not core. Most often the neighbouring tile has no label there. We do not know why those labels are "
        "absent, and some of these mitochondria may really end at the border. Labels may also be missing near "
        "these borders in general, so counts and densities there may be too low: do not treat them as final.",
        (f"- **Minimum size.** {s_all[TOO_SMALL]:,} listed mitochondria have fewer than {ctx['min_voxels']:,} voxels, "
         "the minimum set for this delivery (`too_small`). They are not core."
         if ctx["min_voxels"] else "- **Minimum size.** None was set for this delivery, so `too_small` is always "
         "`false`."),
        (f"- **Doubtful lengths.** {s_all['length_noted']:,} listed mitochondria have a `length_note` from a reviewer; "
         "their lengths are left out of the length statistics. The notes come from a review of core mitochondria "
         "only: an empty `length_note` on a row that is not core does not mean its length was checked."
         if ctx["lengths_reviewed"] else "- **Doubtful lengths.** No lengths were reviewed for this delivery, so "
         "`length_note` is always empty."),
        *readme_length_status_lines(s_all),
        "- Seam decisions are human or rule judgements and can be wrong; a wrong yes joins two mitochondria, a "
        "wrong no splits one.",
        "",
        "## Provenance",
        "",
        f"- Delivery generated: {ctx['generated_at']}, code revision `{ctx['revision']}`.",
        f"- Delivery format version: {DELIVERY_FORMAT_VERSION}.",
        f"- Measurements (`stitch_measure`) finished {ctx['run'].get('finished_at', 'unknown')}, code revision "
        f"`{ctx['run'].get('code_revision', 'unknown')}`"
        + (f", command `{ctx['run']['command']}`" if ctx["run"].get("command") else "") + ".",
        f"- Tile borders (`stitch_border_stops`) checked {ctx['border_run'].get('finished_at', 'unknown')}, code "
        f"revision `{ctx['border_run'].get('code_revision', 'unknown')}`.",
        f"- Method version of the measurements: `{ctx['run'].get('method_version', 'not recorded')}`.",
        f"- Input tiles ({len(ctx['tiles'])}), with the file each was read from:",
        "",
        "| Tile | File | Proofread |",
        "|------|------|-----------|",
        *[f"| `{t.name}` | `{t.path}` | {'no' if t.name in ctx['unproofread'] else 'yes'} |" for t in ctx["tiles"]],
        "",
    ]
    if ctx["no_region"]:
        lines += [f"- Tiles without a region file (counted as entirely outside the region): "
                  f"{', '.join(f'`{t}`' for t in ctx['no_region'])}.", ""]
    return "\n".join(lines)


# --- entry point -------------------------------------------------------------

@dataclass
class DeliverResult:
    out: Path
    rows: list[dict]
    excluded: list[dict]
    summary: list[dict]
    decisions: DecisionStats
    notes_not_listed: list[int]     # objects with a length note that mitochondria.csv does not list


def run_deliver(work, *, out=None, exclude_global_ids=None, overwrite: bool = False, auto_decisions=None,
                spot_checks=(), min_voxels: int = 0, length_notes=None,
                generated_at: str | None = None) -> DeliverResult:
    work = Path(work)
    if min_voxels < 0:
        raise StitchingError("--min-voxels must be 0 (off) or more")
    data = check_consistency(work)
    fields = data.measurement_fields
    if data.measurements and REGION_VOXELS not in fields:
        raise StitchingError("measurements.csv has no region columns; the delivery is region-only, so run "
                             "stitch_ids --regions and the later phases")
    if data.measurements and any(f not in fields for f in (*BBOX_FIELDS, *CENTER_FIELDS)):
        raise StitchingError("measurements.csv has no bounding boxes or centroids; rerun stitch_measure (phase 6)")
    run = load_measure_run(work)
    check_method_version(run)
    voxel = tuple(float(v) for v in run["voxel_size_zyx_nm"])
    voxel_nm3 = voxel[0] * voxel[1] * voxel[2]
    excluded = read_exclusions(exclude_global_ids, data.objects) if exclude_global_ids else {}
    stats = decision_stats(work, data.resolved, auto_decisions, spot_checks)
    border_stops, border_run = read_border_stops(work)
    notes = (read_length_notes(length_notes, {int(r["object_id"]): r for r in data.measurements})
             if length_notes else {})

    out = Path(out) if out else work / "delivery"
    if out.exists() and any(out.iterdir()) and not overwrite:
        raise StitchingError(f"{out} is not empty; pass --overwrite to replace {', '.join(DELIVERY_FILES)}")

    rows, flags = [], []
    for r in sorted(data.measurements, key=lambda r: int(r["object_id"])):
        if int(r[REGION_VOXELS]) == 0 or int(r["object_id"]) in excluded:
            continue
        o = int(r["object_id"])
        row, f = mito_row(r, voxel_nm3, stops_at_border=o in border_stops, min_voxels=min_voxels, note=notes.get(o))
        rows.append(row)
        flags.append(f)
    core = [i for i, r in enumerate(rows) if r["core"] == "true"]
    s_all = summarise(rows, flags)
    s_core = summarise([rows[i] for i in core], [flags[i] for i in core])
    summary = [{"metric": m, "all": s_all[m], "core": s_core[m]} for m in SUMMARY_METRICS]

    member = {int(r["global_id"]): r for r in data.id_rows}
    by_object = {int(r["object_id"]): r for r in data.summary}
    excluded_rows = []
    for o, ids in sorted(excluded.items()):
        s = by_object[o]
        region = sum(int(member[g].get(REGION_VOXELS) or 0) for g in data.groups[o])
        excluded_rows.append({"mito_id": o, "excluded_global_ids": ";".join(map(str, ids)),
                              "n_tiles": len(s["tiles"].split(";")), "tiles": s["tiles"],
                              "volume_um3": repr(int(s["total_voxel_count"]) * voxel_nm3 / 1e9),
                              "reaches_region": _bool(region > 0)})

    tiles = load_tiles_csv(work)
    no_region = []
    if (work / "region_pairing.csv").exists():
        no_region = [r["tile"] for r in read_csv(work / "region_pairing.csv") if r["status"] == "no_region"]
    export_path = work / "export_run.json"      # written by stitch_export, when a layer was exported
    ctx = {
        "export": json.loads(export_path.read_text()) if export_path.exists() else None,
        "carry": carry_stats(work, data.resolved),
        "work": str(work), "voxel": voxel, "decisions": stats, "summary_all": s_all, "summary_core": s_core,
        "excluded_count": len(excluded_rows), "max_crop_voxels": int(run["max_crop_voxels"]),
        "unproofread": list(run.get("unproofread_tiles", [])), "run": run, "tiles": tiles, "no_region": no_region,
        "revision": code_revision(), "raw_excess": raw_length_excess(rows),
        "min_voxels": min_voxels, "lengths_reviewed": bool(length_notes), "border_run": border_run,
        "generated_at": generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    }
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "mitochondria.csv", MITO_FIELDS, rows)
    write_csv(out / "summary.csv", SUMMARY_FIELDS, summary)
    write_csv(out / "excluded.csv", EXCLUDED_FIELDS, excluded_rows)
    (out / "README.md").write_text(build_readme(ctx))
    listed = {int(r["mito_id"]) for r in rows}
    return DeliverResult(out, rows, excluded_rows, summary, stats, sorted(set(notes) - listed))
