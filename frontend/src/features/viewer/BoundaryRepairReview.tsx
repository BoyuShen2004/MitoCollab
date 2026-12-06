import { useEffect, useMemo, useRef, useState } from "react";
import { labelColor } from "./labelColor";
import { findRepairs, type RepairBox, type RepairCandidate } from "./boundaryRepair";

export interface RepairInput {
  box: RepairBox;
  active: number;
  before: Int32Array;
  allowed: Uint8Array;
  blocked: ReadonlySet<number>;
}

function Crop({ input, candidate, view }: {
  input: RepairInput; candidate?: RepairCandidate; view: "Before" | "Proposed" | "Changed pixels";
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const ctx = canvas.current?.getContext("2d");
    if (!ctx || !canvas.current) return;
    const width = input.box.x1 - input.box.x0 + 1;
    const height = input.before.length / width;
    const pixels = candidate?.pixels ?? [];
    const xs = pixels.map(i => i % width), ys = pixels.map(i => Math.floor(i / width));
    const x0 = pixels.length ? Math.max(0, Math.min(...xs) - 12) : 0;
    const x1 = pixels.length ? Math.min(width - 1, Math.max(...xs) + 12) : width - 1;
    const y0 = pixels.length ? Math.max(0, Math.min(...ys) - 12) : 0;
    const y1 = pixels.length ? Math.min(height - 1, Math.max(...ys) + 12) : height - 1;
    canvas.current.width = x1 - x0 + 1;
    canvas.current.height = y1 - y0 + 1;
    const img = ctx.createImageData(canvas.current.width, canvas.current.height);
    const changed = new Set(pixels);
    for (let y = y0; y <= y1; y++) for (let x = x0; x <= x1; x++) {
      const i = y * width + x, dest = 4 * ((y-y0)*img.width + x-x0);
      const proposed = view === "Proposed" && changed.has(i);
      const id = proposed && candidate ? candidate.to : input.before[i];
      const color = view === "Changed pixels" ? (changed.has(i) ? [255,255,255] : [0,0,0]) : labelColor(id);
      for (let c = 0; c < 3; c++) img.data[dest+c] = color[c];
      img.data[dest+3] = 255;
    }
    ctx.putImageData(img, 0, 0);
  }, [input, candidate, view]);
  return <figure><figcaption>{view}</figcaption><canvas ref={canvas} aria-label={view} /></figure>;
}

export function BoundaryRepairReview({ input, onClose, onApply }: {
  input: RepairInput; onClose: () => void; onApply: (candidate: RepairCandidate) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const results = useMemo(() => findRepairs(input.before, input.box.x1-input.box.x0+1,
    input.active, input.allowed, input.blocked), [input]);
  const [index, setIndex] = useState(0);
  useEffect(() => { dialog.current?.showModal(); }, []);
  const candidate = results[index];
  return <dialog className="boundary-repair-dialog" ref={dialog} aria-label="Repair boundary"
    onKeyDown={e=>e.stopPropagation()} onCancel={e=>{e.preventDefault();onClose();}}>
    <h2>Repair boundary · #{input.active}</h2>
    <div className="boundary-repair-crops">{(candidate ? ["Before", "Proposed", "Changed pixels"] as const : ["Before"] as const).map(view =>
      <Crop key={view} input={input} candidate={candidate} view={view} />)}</div>
    <p role="status">{candidate ? `Candidate ${index+1} of ${results.length} · ${candidate.pixels.length} ${candidate.pixels.length === 1 ? "pixel" : "pixels"} · #${candidate.from} → #${candidate.to}` :
      "No small contact errors found in this box."}</p>
    <div className="row">{results.length > 1 && <>
      <button disabled={!index} onClick={()=>setIndex(index - 1)}>Previous</button>
      <button disabled={index + 1 >= results.length} onClick={()=>setIndex(index + 1)}>Next</button></>}
      <button onClick={onClose}>Cancel</button>
      <button disabled={!candidate} onClick={()=>candidate && onApply(candidate)}>Apply to draft</button></div>
  </dialog>;
}
