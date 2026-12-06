import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { SplitSeedSection, type PlaneLoader, type SectionPoint } from "./SplitSeedSection";
import { createVoxelReticle } from "./voxelReticle";
import { voxelSurface } from "./voxelPreview";

// Match the main 3D panel: image rows increase downwards.
const labelToScene = new THREE.Matrix4().makeScale(1, -1, 1);
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import {
  chooseBinarySplit, previewBinarySplit, type BinarySplitCandidate, type BinarySplitInput,
  type PlannedLabelSlice, type Axis, type VolumeMeta, type WatershedSeed, type SplitPlane, type FragmentRegion, type FragmentOutline,
} from "../../api/viewer";

type ScreenPoint = { x: number; y: number };

function CutLine({ onLine }: { onLine: (start: ScreenPoint, end: ScreenPoint) => void }) {
  const [start, setStart] = useState<ScreenPoint | null>(null);
  const [end, setEnd] = useState<ScreenPoint | null>(null);
  const position = (event: React.MouseEvent<SVGSVGElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    return { x: (event.clientX-rect.left)/rect.width, y: (event.clientY-rect.top)/rect.height };
  };
  return <svg className="split-cut-line" aria-label="Mark the cut with two clicks"
    onPointerMove={event => { if (start) setEnd(position(event)); }}
    onClick={event => {
      const point = position(event);
      if (!start) { setStart(point); setEnd(point); return; }
      const rect = event.currentTarget.getBoundingClientRect();
      if (Math.hypot((point.x-start.x)*rect.width,(point.y-start.y)*rect.height) >= 5) onLine(start, point);
    }}>
    {start && end && <g stroke="#ffe449" strokeWidth="2">
      <line x1={start.x*100+"%"} y1={start.y*100+"%"} x2={end.x*100+"%"} y2={end.y*100+"%"}/>
      <circle cx={start.x*100+"%"} cy={start.y*100+"%"} r="4" fill="#ffe449" />
    </g>}
  </svg>;
}

type OutlinePoint = [number, number];
type Outline = { points: OutlinePoint[]; freehand: boolean };

// The selection API accepts 128 vertices. Sample the whole dragged path by
// traveled screen distance so a long stroke still includes the closing arc.
function fitOutline(points: OutlinePoint[], box: DOMRect): OutlinePoint[] {
  const limit = 128;
  if (points.length <= limit) return points;
  const distance = [0];
  for (let i = 1; i < points.length; i++) {
    distance.push(distance[i-1] + Math.hypot((points[i][0]-points[i-1][0])*box.width,
      (points[i][1]-points[i-1][1])*box.height));
  }
  const fitted = [points[0]];
  let end = 1;
  for (let i = 1; i < limit-1; i++) {
    const target = i * distance[distance.length-1] / (limit-1);
    while (end < points.length-1 && distance[end] < target) end++;
    const fraction = (target-distance[end-1]) / (distance[end]-distance[end-1]);
    const a = points[end-1], b = points[end];
    fitted.push([a[0]+fraction*(b[0]-a[0]), a[1]+fraction*(b[1]-a[1])]);
  }
  return [...fitted, points[points.length-1]];
}

function FragmentPolygon({ onFinish }: { onFinish: (polygon: OutlinePoint[]) => void }) {
  const [history, setHistory] = useState<Outline[]>([]);
  const [drawing, setDrawing] = useState<OutlinePoint[] | null>(null);
  const stroke = useRef<{id: number; box: DOMRect; path: OutlinePoint[]; dragged: boolean} | null>(null);
  const outline = history[history.length-1];
  const points = drawing ?? outline?.points ?? [];
  const position = (x: number, y: number, box: DOMRect): OutlinePoint =>
    [Math.max(0, Math.min(1, (x-box.left)/box.width)), Math.max(0, Math.min(1, (y-box.top)/box.height))];
  const sample = (event: React.PointerEvent<SVGSVGElement>) => {
    const current = stroke.current;
    if (!current || current.id !== event.pointerId) return;
    const {path, box} = current;
    const samples = event.nativeEvent.getCoalescedEvents?.() ?? [];
    for (const e of [...samples, event.nativeEvent]) {
      const p = position(e.clientX, e.clientY, box);
      const last = path[path.length-1];
      if (!current.dragged && Math.hypot((p[0]-path[0][0])*box.width, (p[1]-path[0][1])*box.height) >= 3) current.dragged = true;
      if (Math.hypot((p[0]-last[0])*box.width, (p[1]-last[1])*box.height) >= 1) path.push(p);
    }
    if (current.dragged) setDrawing([...path]);
  };
  const cancel = (id: number) => {
    if (stroke.current?.id === id) { stroke.current = null; setDrawing(null); }
  };
  return <>
    <svg className="split-cut-line" aria-label="Outline fragment" viewBox="0 0 100 100" preserveAspectRatio="none"
      onPointerDown={e => {
        if (e.button !== 0 || !e.isPrimary || stroke.current) return;
        const box = e.currentTarget.getBoundingClientRect();
        stroke.current = {id:e.pointerId, box, path:[position(e.clientX,e.clientY,box)], dragged:false};
        e.currentTarget.setPointerCapture(e.pointerId);
      }}
      onPointerMove={sample}
      onPointerCancel={e => cancel(e.pointerId)} onLostPointerCapture={e => cancel(e.pointerId)}
      onPointerUp={e => {
        const current = stroke.current;
        if (!current || current.id !== e.pointerId) return;
        sample(e);
        const previous = outline?.freehand ? [] : outline?.points ?? [];
        if (current.dragged && current.path.length >= 3) {
          setHistory([...history, {points:fitOutline(current.path,current.box), freehand:true}]);
        } else if (!current.dragged && previous.length < 128) {
          setHistory([...history, {points:[...previous,current.path[0]], freehand:false}]);
        }
        cancel(e.pointerId);
      }}>
      <polygon points={points.map(([x,y]) => `${100*x},${100*y}`).join(" ")}
        fill="rgba(255,210,0,.18)" stroke="#ffe449" strokeWidth="2" vectorEffect="non-scaling-stroke" />
      {!drawing && !outline?.freehand && points.map(([x,y],i) => <circle key={i} cx={100*x} cy={100*y} r=".65" fill="#ffe449" />)}
    </svg>
    <div className="row fragment-polygon-actions">
      <button disabled={!history.length || !!drawing} onClick={() => setHistory(history.slice(0,-1))}>{outline?.freehand ? "Undo outline" : "Undo point"}</button>
      <button disabled={points.length < 3 || !!drawing} onClick={() => onFinish(points.map(([x,y]) => [2*x-1,1-2*y]))}>Preview selection</button>
    </div>
  </>;
}

// Capture only a right-button stroke before OrbitControls sees it. Left drag
// and wheel events reach the real canvas and retain its native camera controls.
function OutlineStage({ enabled, busy, projection, onOutline, children }: {
  enabled: boolean; busy: boolean; projection: () => number[] | undefined;
  onOutline: (outline: FragmentOutline) => void; children: React.ReactNode;
}) {
  const stroke = useRef<{ id: number; box: DOMRect; points: OutlinePoint[]; projection: number[] } | null>(null);
  const [path, setPath] = useState<OutlinePoint[]>([]);
  const clear = () => { stroke.current = null; setPath([]); };
  const sample = (e: React.PointerEvent<HTMLDivElement>) => {
    const active = stroke.current;
    if (!active || e.pointerId !== active.id) return;
    const {box, points} = active;
    for (const event of [...(e.nativeEvent.getCoalescedEvents?.() ?? []), e.nativeEvent]) {
      const x = Math.max(0, Math.min(1, (event.clientX-box.left)/box.width));
      const y = Math.max(0, Math.min(1, (event.clientY-box.top)/box.height));
      const prev = points[points.length-1];
      if (!prev || Math.hypot((prev[0]-x)*box.width, (prev[1]-y)*box.height) >= 1) points.push([x,y]);
    }
  };
  return <div className="split-cut-stage"
    onContextMenuCapture={e => { if (enabled) e.preventDefault(); }}
    onWheelCapture={e => { if (stroke.current) e.stopPropagation(); }}
    onPointerDownCapture={e => {
      if (!enabled || e.button !== 2 || !e.isPrimary) return;
      e.preventDefault(); e.stopPropagation();
      if (busy || stroke.current || e.buttons !== 2) return;
      const matrix = projection();
      if (!matrix) return;
      stroke.current = { id: e.pointerId, points: [], box: e.currentTarget.getBoundingClientRect(), projection: matrix };
      e.currentTarget.setPointerCapture(e.pointerId);
      sample(e);
    }}
    onPointerMoveCapture={e => {
      if (stroke.current?.id !== e.pointerId) return;
      e.stopPropagation(); sample(e); setPath([...stroke.current.points]);
    }}
    onPointerCancel={e => { if (stroke.current?.id === e.pointerId) clear(); }}
    onLostPointerCapture={e => { if (stroke.current?.id === e.pointerId) clear(); }}
    onPointerUpCapture={e => {
      const active = stroke.current;
      if (!active || e.pointerId !== active.id) return;
      e.stopPropagation(); sample(e); clear();
      if (active.points.length < 3) return;
      const points = fitOutline(active.points, active.box);
      onOutline({projection: active.projection, polygon: points.map(([x,y]) => [2*x-1,1-2*y])});
    }}>
    {children}
    {path.length > 0 && <svg className="split-cut-line" style={{pointerEvents:"none"}} viewBox="0 0 100 100" preserveAspectRatio="none">
      <polygon points={path.map(([x,y]) => `${100*x},${100*y}`).join(" ")}
        fill="rgba(255,210,0,.18)" stroke="#ffe449" strokeWidth="2" vectorEffect="non-scaling-stroke" />
    </svg>}
  </div>;
}

function SplitSurfaces({ first, selected, marking, setMarking, busy, onPlane, onOutline, fragmentOnly, canRefine, picked, layer }: {
  first: BinarySplitCandidate; selected: BinarySplitCandidate; marking: boolean;
  fragmentOnly: boolean; canRefine: boolean;
  picked: WatershedSeed | null; layer: number | null;
  setMarking: (value: boolean) => void; busy: boolean; onPlane: (plane: SplitPlane) => void; onOutline: (outline: FragmentOutline) => void;
}) {
  const [outlineMode, setOutlineMode] = useState(false);
  const [refine, setRefine] = useState(false);
  const intersect = canRefine && refine;
  const finishOutline = (outline: FragmentOutline) => onOutline(
    intersect ? {...outline, operation: "intersect"} : outline
  );
  const cameraRef = useRef<THREE.PerspectiveCamera | null>(null);
  const host = useRef<HTMLDivElement>(null);
  const locate = useRef<((pick: WatershedSeed | null, layer: number | null) => void) | null>(null);
  const selectView = useRef<((candidate: BinarySplitCandidate) => void) | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  useEffect(() => {
    const el = host.current;
    if (!el) return;
    let renderer: THREE.WebGLRenderer;
    try { renderer = new THREE.WebGLRenderer({ antialias: true }); }
    catch { setUnavailable(true); return; }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    el.appendChild(renderer.domElement);
    const scene = new THREE.Scene();
    scene.background = new THREE.Color(0x141c25);
    const materials = [0x3ad7ce, 0xffa549].map(color => new THREE.MeshStandardMaterial({
      color, side: THREE.DoubleSide, roughness: 0.8,
    }));
    scene.add(new THREE.HemisphereLight(0xffffff, 0xb4bfc8, 1.7));
    const camera = new THREE.PerspectiveCamera(38, 1, 0.01, 10000);
    cameraRef.current = camera;
    const lamp = new THREE.DirectionalLight(0xffffff, 2);
    lamp.position.set(1, 2, 4);
    camera.add(lamp);
    scene.add(camera);
    const groups = new Map<string, THREE.Group>();
    function surface(c: BinarySplitCandidate) {
      const existing = groups.get(c.key);
      if (existing) return existing;
      const group = c.voxels ? voxelSurface(c.voxels, renderer.capabilities.maxTextureSize) : new THREE.Group();
      group.scale.y = -1;
      c.meshes?.forEach(({ xyz, triangles }, part) => {
        const geom = new THREE.BufferGeometry();
        geom.setAttribute("position", new THREE.Float32BufferAttribute(xyz, 3));
        geom.setIndex(triangles);
        geom.computeVertexNormals();
        group.add(new THREE.Mesh(geom, materials[part]));
      });
      scene.add(group);
      groups.set(c.key, group);
      return group;
    }
    const bounds = new THREE.Box3().setFromObject(surface(first));
    const sphere = bounds.getBoundingSphere(new THREE.Sphere());
    const radius = Math.max(1, sphere.radius);
    camera.near = radius / 1000;
    camera.far = radius * 100;
    camera.position.copy(sphere.center).addScaledVector(new THREE.Vector3(0.8, 0.6, 1).normalize(), radius * 3.7);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.target.copy(sphere.center);
    controls.update();
    const draw = () => renderer.render(scene, camera);
    controls.addEventListener("change", draw);
    function resize() {
      const {clientWidth: w, clientHeight: h} = el!;
      if (!w || !h) return;
      renderer.setSize(w, h);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      draw();
    }
    selectView.current = (candidate) => {
      const active = surface(candidate);
      groups.forEach((group, key) => {
        group.visible = group === active;
        if (!group.visible && group.userData.manual) {
          group.children.forEach(obj => (obj as THREE.Mesh).geometry.dispose());
          group.userData.releaseMaterials?.();
          scene.remove(group);
          groups.delete(key);
        }
      });
      active.userData.manual = candidate.name === "Manual cut" || candidate.name === "Fragment selection";
      draw();
    };
    const reticle = createVoxelReticle();
    const plane = new THREE.LineLoop(
      new THREE.BufferGeometry().setFromPoints([
        new THREE.Vector3(0,0,0), new THREE.Vector3(1,0,0),
        new THREE.Vector3(1,1,0), new THREE.Vector3(0,1,0),
      ]),
      new THREE.LineBasicMaterial({color: 0xffe34d, transparent: true, opacity: 0.55, depthTest: false, depthWrite: false}),
    );
    plane.name = "EM section";
    plane.visible = false;
    plane.renderOrder = 9;
    scene.add(reticle, plane);
    locate.current = (pick, layerZ) => {
      const grid = first.voxels, origin = first.origin;
      if (!grid || !origin) return;
      const [oz, oy, ox] = origin;
      const [sz, sy, sx] = grid.spacing;
      const unit = Math.min(sz, sy, sx);
      plane.visible = layerZ !== null;
      if (layerZ !== null) {
        plane.scale.set(grid.shape[2]*sx/unit, -grid.shape[1]*sy/unit, 1);
        plane.position.set(-0.5*sx/unit, 0.5*sy/unit, (layerZ-oz)*sz/unit);
      }
      reticle.visible = pick !== null;
      if (pick) {
        reticle.position.set((pick.x-ox)*sx/unit, -(pick.y-oy)*sy/unit, (pick.z-oz)*sz/unit);
        camera.updateMatrixWorld();
        const projected = reticle.position.clone().project(camera);
        if (Math.abs(projected.x)>0.96 || Math.abs(projected.y)>0.96 || Math.abs(projected.z)>1) {
          camera.position.add(reticle.position).sub(controls.target);
          controls.target.copy(reticle.position);
          controls.update();
        }
      }
      draw();
    };
    const observer = new ResizeObserver(resize);
    observer.observe(el);
    resize();
    return () => {
      cameraRef.current = null;
      selectView.current = null;
      locate.current = null;
      reticle.geometry.dispose(); reticle.material.map?.dispose(); reticle.material.dispose();
      plane.geometry.dispose(); plane.material.dispose();
      observer.disconnect();
      controls.dispose();
      groups.forEach(g => {
        g.children.forEach(obj => (obj as THREE.Mesh).geometry.dispose());
        g.userData.releaseMaterials?.();
      });
      materials.forEach(m => m.dispose());
      renderer.dispose();
      renderer.forceContextLoss();
      renderer.domElement.remove();
    };
  }, [first]);
  useEffect(() => { selectView.current?.(selected); }, [selected, first]);
  useEffect(() => { locate.current?.(picked, layer); }, [picked, layer, first]);
  const cut = (start: ScreenPoint, end: ScreenPoint) => {
    const camera = cameraRef.current;
    if (!camera || !selected.frame) return;
    const ray = (point: ScreenPoint) => new THREE.Vector3(2*point.x-1, 1-2*point.y, 0.5)
      .unproject(camera).sub(camera.position).normalize();
    // Both viewing rays and the camera center lie in the indicated plane.
    const normal = ray(start).cross(ray(end)).normalize();
    onPlane({ frame: selected.frame, normal: [normal.x, -normal.y, normal.z], offset: normal.dot(camera.position) });
  };
  const projection = () => {
    const camera = cameraRef.current;
    if (!camera) return;
    camera.updateMatrixWorld();
    return new THREE.Matrix4().multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse)
      .multiply(labelToScene).toArray();
  };
  return <>
    <OutlineStage enabled={outlineMode && !marking} busy={busy} projection={projection} onOutline={finishOutline}>
      <div className="binary-split-surfaces" ref={host} aria-label="Rotatable 3D split preview">
        {unavailable && <p>WebGL is unavailable. Inspect the EM section below.</p>}
      </div>
      {marking && (outlineMode ? <FragmentPolygon onFinish={polygon => {
        const matrix = projection();
        if (matrix) finishOutline({polygon, projection: matrix});
      }} /> : <CutLine onLine={cut} />)}
    </OutlineStage>
    <figcaption>{marking && outlineMode ? "Drag to outline, or click vertices and preview the selection." : marking ? "Click the two ends of a line across the desired cut." : outlineMode && intersect ? "Left drag to rotate · Right drag around the orange voxels to keep from this view." : outlineMode ? "Left drag to rotate · Right drag to add an outline · Scroll to zoom. Each outline selects through the label depth." : selected.voxels ? "Native voxels · Physical spacing · Drag to rotate · Scroll to zoom" : "Drag to rotate · Scroll to zoom"}</figcaption>
    {selected.frame && !unavailable && <div className="row">
      {!fragmentOnly && <button type="button" className="secondary" disabled={busy}
        onClick={() => { setOutlineMode(false); setMarking(!marking || outlineMode); }}>
        {marking && !outlineMode ? "Cancel line" : "Draw cut"}</button>}
      <button type="button" className="secondary" aria-pressed={outlineMode} disabled={busy}
        onClick={() => { setMarking(false); setOutlineMode(!outlineMode); }}>Outline fragment</button>
      {outlineMode && canRefine && <label>Next outline <select value={intersect ? "intersect" : "add"} disabled={busy || marking}
        onChange={event => setRefine(event.target.value === "intersect")}>
        <option value="add">Add to selection</option>
        <option value="intersect">Keep overlap only</option>
      </select></label>}
      {outlineMode && <button type="button" className="secondary" aria-pressed={marking} disabled={busy}
        onClick={() => setMarking(!marking)}>{marking ? "Cancel drawing" : "Draw with left button"}</button>}
    </div>}
  </>;
}

export default function BinarySplitReview({ taskId, input, volumeShape, loadPlane, onClose, onReturnPoints, onApply }: {
  volumeShape: VolumeMeta["shape"]; loadPlane: PlaneLoader;
  taskId: number;
  input: BinarySplitInput;
  onClose: () => void;
  onReturnPoints: (points: SectionPoint[]) => void;
  /** `newLabelIds`: ids the plan creates (none for a fragment move), so the
   * canvas can register them as Proposed with origin "split". */
  onApply: (axis: Axis, slices: PlannedLabelSlice[], newLabelIds: number[]) => Promise<boolean>;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [candidates, setCandidates] = useState<BinarySplitCandidate[]>([]);
  const [selected, setSelected] = useState(0);
  const [complete, setComplete] = useState(false);
  const [error, setError] = useState("");
  const [manual, setManual] = useState<{candidate: BinarySplitCandidate; selection: {plane: SplitPlane} | {region: FragmentRegion}} | null>(null);
  const [action, setAction] = useState("");
  const [targetId, setTargetId] = useState("");
  const target = action === "remove" ? 0 : Number(targetId);
  const validTarget = action === "remove" || (action === "transfer" && Number.isSafeInteger(target) && target > 0 && target !== input.label);
  const [marking, setMarking] = useState(false);
  const [cutPending, setCutPending] = useState(false);
  const [cutError, setCutError] = useState("");
  const [applying, setApplying] = useState(false);
  const [editingPoints, setEditingPoints] = useState(false);
  const [editorZ, setEditorZ] = useState<number | null>(null);
  const [picked, setPicked] = useState<WatershedSeed | null>(null);
  const [points, setPoints] = useState<SectionPoint[]>(() => input.seeds.filter((p): p is SectionPoint => !!p.group));
  const [previewInput, setPreviewInput] = useState(input);
  const [updating, setUpdating] = useState(false);
  const [pointError, setPointError] = useState("");
  const confirmedPoints = previewInput.seeds.filter((p): p is SectionPoint => !!p.group);
  const dirtyPoints = points.length !== confirmedPoints.length || points.some((p,i) => {
    const old = confirmedPoints[i];
    return old?.group !== p.group || old.z !== p.z || old.y !== p.y || old.x !== p.x;
  });
  const controller = useRef<AbortController | null>(null);
  useEffect(() => {
    const el = dialog.current!;
    el.showModal();
    const request = new AbortController();
    controller.current = request;
    setManual(null); setMarking(false); setCutPending(false); setCutError("");
    setCandidates([]);
    setSelected(0);
    setComplete(false);
    setError("");
    previewBinarySplit(taskId, input, request.signal, candidate => {
      if (!request.signal.aborted) setCandidates(previous => [...previous, candidate]);
    }).then(() => {
      if (!request.signal.aborted) setComplete(true);
    }).catch(e => { if (!request.signal.aborted) setError(e.message); });
    return () => { request.abort(); el.close(); };
  }, [taskId, input]);
  const candidate = selected === -1 ? manual?.candidate : candidates[selected];
  const sectionZ = (editingPoints ? editorZ : null) ?? candidate?.section.z;
  const activePick = picked && picked.z === sectionZ ? picked : null;
  const origin = candidate?.origin, grid = candidate?.voxels;
  const region = selected === -1 && manual && "region" in manual.selection ? manual.selection.region : undefined;
  const outlines = region?.outlines ?? [];
  const updateFromPoints = async () => {
    const signal = controller.current?.signal;
    if (!candidate || !signal || signal.aborted || updating || !dirtyPoints) return;
    const next = {...input, seeds: points};
    setUpdating(true); setPointError("");
    try {
      const results: BinarySplitCandidate[] = [];
      await previewBinarySplit(taskId, next, signal, proposal => {
        if (proposal.frame !== candidate.frame) throw new Error("The label changed. Reopen the split preview.");
        results.push(proposal);
      });
      if (signal.aborted) return;
      if (!results.length) throw new Error("No A/B candidates returned.");
      setPreviewInput(next); setManual(null); setSelected(0); setCandidates(results);
      setCutError(""); setError("");
    } catch (e) {
      if (!signal.aborted) setPointError(e instanceof Error ? e.message : "Could not update the split.");
    } finally { if (!signal.aborted) setUpdating(false); }
  };
  const previewCut = async (selection: {plane: SplitPlane} | {region: FragmentRegion}) => {
    const signal = controller.current?.signal;
    if (!signal || signal.aborted || cutPending || updating || dirtyPoints) return;
    setMarking(false); setCutPending(true); setCutError("");
    try {
      await previewBinarySplit(taskId, { ...previewInput, ...selection }, signal, result => {
        if (signal.aborted) return;
        const expected = "region" in selection ? ["Fragment selection", selection.region.frame] : ["Manual cut", selection.plane.frame];
        if (result.name !== expected[0] || result.frame !== expected[1]) throw new Error("Reopen the preview to draw a cut.");
        setManual({candidate: result, selection}); setSelected(-1);
      });
    } catch (e) {
      if (!signal.aborted) setCutError(e instanceof Error ? e.message : "Could not preview the cut.");
    } finally { if (!signal.aborted) setCutPending(false); }
  };
  const select = (index: number) => { setMarking(false); setCutError(""); setSelected(index); };
  const addOutline = (outline: FragmentOutline) => {
    if (!candidate?.frame || cutPending) return;
    if (outlines.length >= 64) {
      setCutError("64 outlines selected. Apply the selection or undo an outline.");
      return;
    }
    void previewCut({region: {frame: candidate.frame, outlines: [...outlines, outline]}});
  };
  const undoOutline = () => {
    if (!region || cutPending) return;
    if (outlines.length > 1) {
      void previewCut({region: {...region, outlines: outlines.slice(0, -1)}});
    } else {
      setManual(null); select(0);
    }
  };
  const apply = async () => {
    if (!candidate?.counts[1] || updating || dirtyPoints || applying || !controller.current || (input.fragment && (!validTarget || selected !== -1))) return;
    const { signal } = controller.current;
    setApplying(true);
    try {
      const plan = await chooseBinarySplit(taskId, selected === -1 && manual ? {...previewInput, ...manual.selection, destination: input.fragment ? target : undefined} : previewInput, candidate.key, signal);
      if (signal.aborted) return;
      if (!await onApply(plan.axis, plan.slices, plan.new_label_ids ?? [])) throw new Error("The split could not be applied. Close and generate a new preview.");
      onClose();
    } catch (e) {
      if (!signal.aborted) setError(e instanceof Error ? e.message : "Could not apply the split.");
    } finally { if (!signal.aborted) setApplying(false); }
  };
  return <dialog className="binary-split-review" ref={dialog} aria-labelledby="binary-split-title"
    onKeyDown={e => e.stopPropagation()} onCancel={e => { e.preventDefault(); if (!applying) onClose(); }}>
    <h2 id="binary-split-title">{input.fragment ? `Edit fragments of #${input.label}` : `Split label #${input.label} into two`}</h2>
    {error && <p role="alert">{error}</p>}
    {!candidate && !error && <p role="status">{input.fragment ? "Loading instance…" : "Generating split candidates…"} </p>}
    {candidate && <>
      <div className="row" role="group" aria-label="Split candidates">
        {candidates.map((c, i) => <button key={c.key} type="button" className={selected === i ? "" : "secondary"}
          aria-pressed={selected === i} disabled={applying || cutPending || updating} onClick={() => select(i)}>{c.name}</button>)}
        {manual && <button type="button" className={selected === -1 ? "" : "secondary"} aria-pressed={selected === -1}
          disabled={applying || cutPending || updating} onClick={() => select(-1)}>{manual.candidate.name}</button>}
      </div>
      {!complete && !error && <p role="status">Loading remaining candidates…</p>}
      {cutPending && <p role="status">Previewing the cut…</p>}
      {cutError && <p role="alert">{cutError} <button type="button" onClick={() => setCutError("")}>Dismiss</button></p>}
      {!input.fragment && candidate.counts[1] === 0 && <p role="status">No automatic split passed the size filter. Draw a cut, outline a fragment, or use Seeds to guide the split.</p>}
      <div className="binary-split-views">
        <figure><SplitSurfaces first={candidates[0]} selected={candidate}
          marking={marking} busy={applying || cutPending || updating || dirtyPoints} setMarking={v => { setCutError(""); setMarking(v); }}
          picked={activePick} layer={editingPoints || activePick ? sectionZ ?? null : null}
          fragmentOnly={!!input.fragment} canRefine={outlines.length > 0} onOutline={addOutline}
          onPlane={plane => void previewCut({plane})} />
          {activePick && <figcaption>2D pick · X {activePick.x} · Y {activePick.y} · Z layer {activePick.z+1}</figcaption>}
        </figure>
        <figure>{editingPoints && candidate.origin && candidate.voxels ? <>
          <SplitSeedSection key={candidate.frame} grid={candidate.voxels} origin={candidate.origin} z={sectionZ ?? candidate.section.z} setZ={setEditorZ} picked={activePick} onPick={setPicked}
            volumeShape={volumeShape} loadPlane={loadPlane} points={points} onPoints={next => {setPoints(next); setPointError("");}}
            busy={updating || applying || cutPending} />
          <div className="row">
            <button disabled={!complete || !dirtyPoints || updating || applying || cutPending || !points.some(p=>p.group==="A") || !points.some(p=>p.group==="B")}
              onClick={()=>void updateFromPoints()}>{updating ? "Updating split…" : "Update split"}</button>
            {dirtyPoints && !updating && <button className="secondary" onClick={()=>{setPoints(confirmedPoints);setPointError("");}}>Discard point edits</button>}
          </div>
          {pointError && <p role="alert">{pointError}</p>}
        </> : <>
          {grid && origin ? <div className="split-seed-stage">
            <div className="split-inspect-image" style={{width:`min(100%, calc(min(38vh, 340px) * ${grid.shape[2]/grid.shape[1]}))`}}>
              <img alt="Raw EM with the two proposed outlines" src={`data:image/png;base64,${candidate.section.png}`}
                style={{aspectRatio: `${grid.shape[2]}/${grid.shape[1]}`}}
                onClick={e => {
                  const box = e.currentTarget.getBoundingClientRect();
                  const x = Math.floor((e.clientX-box.left)*grid.shape[2]/box.width);
                  const y = Math.floor((e.clientY-box.top)*grid.shape[1]/box.height);
                  if (x>=0 && x<grid.shape[2] && y>=0 && y<grid.shape[1])
                    setPicked({x: origin[2]+x, y: origin[1]+y, z: candidate.section.z});
                }} />
              {activePick && <span className="split-image-reticle" aria-hidden="true" style={{
                left: `${100*(activePick.x-origin[2]+0.5)/grid.shape[2]}%`,
                top: `${100*(activePick.y-origin[1]+0.5)/grid.shape[1]}%`,
              }}>⊕</span>}
            </div></div> : <img alt="Raw EM with the two proposed outlines" src={`data:image/png;base64,${candidate.section.png}`} />}
          <figcaption>EM · Z layer {candidate.section.z + 1}{origin && grid && " · Click to locate in 3D"}</figcaption></>}
          {!input.fragment && candidate.voxels && candidate.origin && !editingPoints &&
            <button className="secondary" disabled={cutPending || applying} onClick={()=>{setMarking(false);setEditorZ(candidate.section.z);setEditingPoints(true);}}>Edit A/B points here</button>}
        </figure>
      </div>
      <p><strong className="split-parent">Original #{input.label}</strong> · {candidate.counts[0].toLocaleString()} voxels
        {candidate.counts[1] > 0 && <>{"　"}<strong className="split-child">{input.fragment ? "Selected fragment" : "New label"}</strong> · {candidate.counts[1].toLocaleString()} voxels</>}</p>
      {outlines.length > 0 && <div className="row">
        <span>{outlines.length} {outlines.length === 1 ? "outline" : "outlines"} selected</span>
        <button type="button" className="secondary" disabled={applying || marking || cutPending || updating || dirtyPoints} onClick={undoOutline}>Undo last outline</button>
      </div>}
      {input.fragment && selected === -1 && <div className="row">
        <label>Selected fragment <select disabled={applying} value={action} onChange={e => { setAction(e.target.value); setError(""); }}>
          <option value="">Choose action</option><option value="remove">Remove to background</option>
          <option value="transfer">Move to existing label</option>
        </select></label>
        {action === "transfer" && <label>Destination ID <input type="number" min="1" step="1" disabled={applying}
          value={targetId} onChange={e => { setTargetId(e.target.value); setError(""); }} /></label>}
      </div>}
    </>}
    <div className="row"><button className="secondary" disabled={applying} onClick={()=>{
        if (input.seeds.some(seed => seed.group)) onReturnPoints(points);
        onClose();
      }}>{input.seeds.some(seed => seed.group) ? "Back to A/B points" : "Cancel"}</button>
      <button disabled={updating || dirtyPoints || !candidate?.counts[1] || (input.fragment && (!validTarget || selected !== -1)) || applying || marking || cutPending || !!cutError || !!error} onClick={() => void apply()}>{applying ? "Applying…" : "Apply to draft"}</button></div>
  </dialog>;
}
