import { useEffect, useMemo, useRef, useState } from "react";
import type { Axis, PreviewVoxels, SeedGroup, VolumeMeta, WatershedSeed } from "../../api/viewer";

export type SectionPoint = WatershedSeed & { group: SeedGroup };
export type PlaneLoader = (index: number, signal?: AbortSignal, axis?: Axis) => Promise<string>;

// Decode only complete base64 quartets spanning this Z plane. Four voxel IDs
// share a byte and adjacent planes may start inside the same byte.
function planeLabels(grid: PreviewVoxels, localZ: number) {
  const [, h, w] = grid.shape;
  const start = localZ * h * w;
  const quartet = Math.floor(start / 12);
  const bytes = atob(grid.data.slice(4 * quartet, 4 * Math.ceil((start + h*w) / 12)));
  return (x: number, y: number) => {
    if (x < 0 || y < 0 || x >= w || y >= h) return 0;
    const offset = start + y*w + x - 12*quartet;
    return (bytes.charCodeAt(Math.floor(offset / 4)) >> (2*(offset % 4))) & 3;
  };
}

export function SplitSeedSection({grid, origin, z, setZ, picked, onPick, volumeShape, loadPlane, points, onPoints, busy}: {
  grid: PreviewVoxels; origin: [number, number, number]; z: number; setZ: (layer: number) => void;
  picked: WatershedSeed | null; onPick: (point: WatershedSeed) => void;
  volumeShape: VolumeMeta["shape"]; loadPlane: PlaneLoader; points: SectionPoint[];
  onPoints: (points: SectionPoint[]) => void; busy: boolean;
}) {
  const [z0, y0, x0] = origin;
  const [depth, height, width] = grid.shape;
  const [group, setGroup] = useState<SeedGroup | "locate">("A");
  const [notice, setNotice] = useState("");
  const [loaded, setLoaded] = useState<{z: number; image: HTMLImageElement} | null>(null);
  const [loadError, setLoadError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const canvas = useRef<HTMLCanvasElement>(null);
  const labels = useMemo(() => planeLabels(grid, z-z0), [grid, z, z0]);
  useEffect(() => {
    let current = true;
    setLoadError(""); setNotice("");
    // Debounce a dragged slider; the main viewer owns the shared slice cache.
    const timer = window.setTimeout(async () => {
      try {
        const url = await loadPlane(z, undefined, "z");
        if (!current) return;
        const image = new Image();
        image.src = url;
        await image.decode();
        if (current) setLoaded({z, image});
      } catch {
        if (current) setLoadError("Could not load this EM layer.");
      }
    }, 80);
    return () => { current = false; window.clearTimeout(timer); };
  }, [z, loadPlane, attempt]);

  // Limit display buffers to the resolution of the panel. Hit testing still
  // uses the original voxel coordinates even for a large bounding box.
  const scale = 640 / Math.max(width, height);
  const w = Math.max(1, Math.round(width*scale)), h = Math.max(1, Math.round(height*scale));
  const overlay = useMemo(() => {
    const layer = document.createElement("canvas");
    layer.width=w; layer.height=h;
    const ctx = layer.getContext("2d")!;
    const pixels = ctx.createImageData(w, h);
    for (let y=0; y<h; y++) {
      const row = Math.floor((y+0.5)*height/h);
      for (let x=0; x<w; x++) {
        const col = Math.floor((x+0.5)*width/w);
        const id = labels(col,row);
        if (!id) continue;
        const edge = labels(col-1,row)!==id || labels(col+1,row)!==id || labels(col,row-1)!==id || labels(col,row+1)!==id;
        const i=4*(y*w+x);
        pixels.data[i]=id===1?58:255;
        pixels.data[i+1]=id===1?215:165;
        pixels.data[i+2]=id===1?206:73;
        pixels.data[i+3]=edge?190:25;
      }
    }
    ctx.putImageData(pixels,0,0);
    return layer;
  }, [labels, width, height, w, h]);

  useEffect(() => {
    const ctx = canvas.current?.getContext("2d");
    if (!ctx) return;
    ctx.clearRect(0,0,w,h);
    if (loaded?.z !== z) return;
    const image=loaded.image;
    const sx=image.naturalWidth/volumeShape.x, sy=image.naturalHeight/volumeShape.y;
    ctx.drawImage(image,x0*sx,y0*sy,width*sx,height*sy,0,0,w,h);
    ctx.drawImage(overlay,0,0);
    for (const point of points) {
      if (point.z!==z) continue;
      const x=(point.x-x0+.5)*w/width, y=(point.y-y0+.5)*h/height;
      ctx.fillStyle=point.group==="A"?"#3ad7ce":"#ffa549";
      ctx.strokeStyle="#121a21"; ctx.lineWidth=2;
      ctx.beginPath(); ctx.arc(x,y,5,0,2*Math.PI); ctx.fill(); ctx.stroke();
      ctx.font="bold 16px sans-serif"; ctx.strokeText(point.group,x+6,y-4); ctx.fillText(point.group,x+6,y-4);
    }
    if (picked && picked.z === z) {
      const x = (picked.x - x0 + .5) * w / width, y = (picked.y - y0 + .5) * h / height;
      ctx.beginPath();
      ctx.arc(x, y, 9, 0, 2*Math.PI);
      ctx.moveTo(x-15,y); ctx.lineTo(x-5,y); ctx.moveTo(x+5,y); ctx.lineTo(x+15,y);
      ctx.moveTo(x,y-15); ctx.lineTo(x,y-5); ctx.moveTo(x,y+5); ctx.lineTo(x,y+15);
      ctx.strokeStyle="#171717"; ctx.lineWidth=5; ctx.stroke();
      ctx.strokeStyle="#ffe34d"; ctx.lineWidth=2; ctx.stroke();
    }
  }, [loaded, z, overlay, points, picked, volumeShape, width,height,x0,y0,w,h]);

  return <>
    <div className="split-seed-stage">
      <canvas aria-label="EM layer for A/B points" ref={canvas} width={w} height={h}
        style={{width:`min(100%, calc(min(38vh, 340px) * ${w/h}))`}}
        onClick={event => {
          if (busy || loaded?.z!==z || loadError) return;
          const rect=event.currentTarget.getBoundingClientRect();
          const col=Math.floor((event.clientX-rect.left)*width/rect.width);
          const row=Math.floor((event.clientY-rect.top)*height/rect.height);
          if (col<0 || col>=width || row<0 || row>=height) return;
          onPick({x: col+x0, y: row+y0, z});
          if (group === "locate") { setNotice(""); return; }
          if (!labels(col,row)) { setNotice("Click inside the outlined label."); return; }
          const point={x:col+x0,y:row+y0,z,group};
          const existing=points.find(p=>p.x===point.x && p.y===point.y && p.z===z);
          if (existing) { setNotice("A point already occupies this voxel."); return; }
          setNotice(""); onPoints([...points,point]);
        }} />
    </div>
    <div className="row">
      <button className="secondary" aria-label="Previous preview layer" disabled={z===z0} onClick={()=>setZ(z-1)}>◀</button>
      <label>Z {z+1} <input type="range" aria-label="Preview Z layer" min={z0} max={z0+depth-1} value={z}
        onChange={e=>setZ(Number(e.target.value))}/></label>
      <button className="secondary" aria-label="Next preview layer" disabled={z===z0+depth-1} onClick={()=>setZ(z+1)}>▶</button>
    </div>
    <div className="row">
      <button type="button" className={group==="locate"?"":"secondary"} aria-pressed={group==="locate"}
        disabled={busy} onClick={()=>{setGroup("locate");setNotice("");}}>Locate only</button>
      {(["A","B"] as const).map(id=><button type="button" key={id} disabled={busy} aria-pressed={group===id}
        className={group===id?"":"secondary"} onClick={()=>setGroup(id)}>Mark {id} ({points.filter(p=>p.group===id).length})</button>)}
      <button className="secondary" disabled={busy || !points.length} onClick={()=>{setNotice("");onPoints(points.slice(0,-1));}}>Undo point</button>
    </div>
    <figcaption>{loadError ? <>{loadError} <button onClick={()=>setAttempt(n=>n+1)}>Retry</button></> :
      loaded?.z!==z ? "Loading EM layer…" : notice || (group==="locate" ? "Click the EM image to locate that voxel in 3D." : "Click inside the label. A keeps the original ID; B gets a new ID.")}</figcaption>
  </>;
}
