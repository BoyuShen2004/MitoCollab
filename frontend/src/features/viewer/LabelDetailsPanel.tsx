import { useEffect, useRef, useState } from "react";
import {
  labelDetailsTSV,
  measurementNotes,
  OUTDATED_NOTE,
  UNSAVED_NOTE,
  type LabelDetailsEntry,
  type OpenLabelDetails,
} from "./labelDetails";

const rounded = (value: number | null | undefined, unit = "") =>
  value == null ? "—" : `${Number(value.toPrecision(4))}${unit && ` ${unit}`}`;

/** A mouse click must not leave keyboard focus in the panel: the next viewer
 * shortcut belongs to the canvas. Tab still reaches every control. */
const keepFocus = (event: React.MouseEvent) => event.preventDefault();

/**
 * One mitochondrion's measurements and the list of those opened so far, docked
 * beside the Labels list. Keys pressed inside never reach the viewer.
 */
export default function LabelDetailsPanel({ open, entries, unsaved, onShow, onRemove, onClear, onClose }: {
  open: OpenLabelDetails;
  entries: LabelDetailsEntry[];
  /** The volume has edits that are not saved yet. */
  unsaved: boolean;
  onShow: (id: number) => void;
  onRemove: (id: number) => void;
  onClear: () => void;
  onClose: () => void;
}) {
  const [includeHeaders, setIncludeHeaders] = useState(true);
  const [copied, setCopied] = useState("");
  const [manualText, setManualText] = useState<string | null>(null);
  const copyRef = useRef(0);
  const manualRef = useRef<HTMLTextAreaElement | null>(null);
  const entry = entries.find((candidate) => candidate.id === open.id);

  // What was copied no longer matches the panel once the rows change.
  useEffect(() => {
    copyRef.current += 1;
    setCopied("");
    setManualText(null);
  }, [entries, open.id, includeHeaders, unsaved]);

  useEffect(() => {
    if (manualText == null) return;
    manualRef.current?.focus();
    manualRef.current?.select();
  }, [manualText]);

  const copy = async (rows: LabelDetailsEntry[]) => {
    const attempt = ++copyRef.current;
    const text = labelDetailsTSV(rows, { headers: includeHeaders, unsaved });
    setCopied("");
    setManualText(null);
    let worked = true;
    try {
      // Missing on pages not served over https; refused by some browsers.
      await navigator.clipboard.writeText(text);
    } catch {
      worked = false;
    }
    if (attempt !== copyRef.current) return;
    if (worked) setCopied(rows.length === 1 ? "Copied 1 row" : `Copied ${rows.length} rows`);
    else setManualText(text);
  };

  return (
    <section
      className="card label-details"
      aria-label="Mitochondrion details"
      onKeyDown={(event) => {
        event.stopPropagation();
        if (event.key === "Escape") {
          event.preventDefault();
          onClose();
        }
      }}
    >
      <div className="row spread label-details-head">
        <h3>{open.id == null ? "Details" : `Mito ${open.id}`}</h3>
        <button type="button" className="secondary" aria-label="Close details" title="Close (Esc)"
          onMouseDown={keepFocus} onClick={onClose}>✕</button>
      </div>

      {/* Outside the scrolling body: copying must never need a scroll. */}
      <div className="row label-details-actions">
        <button type="button" className="label-details-copy" onMouseDown={keepFocus} disabled={!entry || open.loading}
          onClick={() => entry && void copy([entry])}>Copy this row</button>
        <button type="button" className="secondary" onMouseDown={keepFocus}
          disabled={entries.length === 0 || open.loading}
          onClick={() => void copy(entries)}>Copy all rows{entries.length > 0 && ` (${entries.length})`}</button>
        <label className="row" onMouseDown={keepFocus}>
          <input type="checkbox" checked={includeHeaders}
            onChange={(event) => setIncludeHeaders(event.target.checked)} />
          Include headers
        </label>
        <span role="status" className="label-details-copied">{copied}</span>
      </div>
      {manualText != null && (
        <div className="label-details-manual">
          <p role="alert">The browser blocked copying. Press Ctrl+C (⌘C on a Mac).</p>
          <textarea ref={manualRef} readOnly rows={1} wrap="off" aria-label="Text to copy" value={manualText}
            onFocus={(event) => event.target.select()} />
        </div>
      )}

      <div className="label-details-body" key={open.id}>
        {open.loading && <p role="status">{entry ? "Checking for changes…" : "Measuring…"}</p>}
        {open.error && (
          <div role="alert" className="label-details-warning">
            <p>
              {open.error}
              {open.notSaved && unsaved && " Save your edits first, then try again."}
              {entry && " The numbers below are from an earlier measurement."}
            </p>
            {open.id != null && (
              <button type="button" className="secondary" onMouseDown={keepFocus}
                onClick={() => onShow(open.id as number)}>Try again</button>
            )}
          </div>
        )}
        {entry && <Measurement entry={entry} unsaved={unsaved} busy={open.loading}
          onRefresh={() => onShow(entry.id)} />}
        {open.id == null && <p className="muted">Pick a mitochondrion below, or choose Details on another label.</p>}

        {entries.length > 0 && (
          <>
            <div className="row spread label-details-list-head">
              <span className="muted">{entries.length} in this list</span>
              <button type="button" className="secondary" onMouseDown={keepFocus} onClick={onClear}>Clear all</button>
            </div>
            <ul className="label-details-list">
              {entries.map((item) => (
                <li key={item.id} className={item.id === open.id ? "label-details-current" : undefined}>
                  <button type="button" className="secondary" onMouseDown={keepFocus}
                    aria-current={item.id === open.id || undefined} title={`Show mito ${item.id}`}
                    onClick={() => onShow(item.id)}>{item.id}</button>
                  <span className="muted">
                    {rounded(item.measurement.row.volume_um3, "µm³")} · {rounded(item.measurement.row.length_um, "µm")}
                  </span>
                  {item.outdated && (
                    <button type="button" className="secondary label-details-outdated" onMouseDown={keepFocus}
                      aria-label={`Refresh mito ${item.id}, out of date`} title={OUTDATED_NOTE}
                      onClick={() => onShow(item.id)}>Out of date · Refresh</button>
                  )}
                  <button type="button" className="secondary" aria-label={`Remove mito ${item.id}`}
                    title="Remove from this list" onMouseDown={keepFocus} onClick={() => onRemove(item.id)}>✕</button>
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
    </section>
  );
}

function Measurement({ entry, unsaved, busy, onRefresh }: {
  entry: LabelDetailsEntry; unsaved: boolean; busy: boolean; onRefresh: () => void;
}) {
  const { row, volume_name: volumeName } = entry.measurement;
  const values: [string, string][] = [
    ["Mito ID", String(entry.id)],
    ["Volume", rounded(row.volume_um3, "µm³")],
    ["Length", rounded(row.length_um, "µm")],
    ["Mean width", rounded(row.width_mean_nm, "nm")],
    ["Largest width", rounded(row.width_max_nm, "nm")],
    ["Surface area", rounded(row.surface_area_um2, "µm²")],
    ["Sphericity", rounded(row.sphericity)],
    ["Tortuosity", rounded(row.tortuosity)],
    ["Branch points", rounded(row.branch_points)],
    ["Voxel count", row.voxel_count.toLocaleString("en-US")],
    ["Touches edge", row.touches_edge == null ? "—" : row.touches_edge ? "Yes" : "No"],
  ];
  return (
    <>
      {entry.outdated && (
        <div className="label-details-warning" role="status">
          <p>{OUTDATED_NOTE}</p>
          <button type="button" className="secondary" disabled={busy} onMouseDown={keepFocus}
            onClick={onRefresh}>Refresh</button>
        </div>
      )}
      {unsaved && <p className="label-details-note">{UNSAVED_NOTE}</p>}
      <dl className={`label-details-values${entry.outdated ? " label-details-stale" : ""}`}>
        {values.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}
      </dl>
      {measurementNotes(entry.measurement).map((note) => <p key={note} className="label-details-note">{note}</p>)}
      <p className="muted label-details-source">
        {volumeName} · measured {entry.measuredAt.toLocaleTimeString()} from the saved labels.
        {" "}IDs belong to this volume only.
      </p>
    </>
  );
}
