import { createVoxelReticle } from "./voxelReticle";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { fetchLabels3DMesh as authedFetchLabels3DMesh, type Labels3DMesh } from "../../api/viewer";
import { labelColor, labelColorCss } from "./labelColor";

/** World-space size the longest axis of the loaded geometry is scaled to, so
 * the camera framing below is the same for a 40-voxel mito and a 4000-voxel
 * one. */
const WORLD_SPAN = 100;

/**
 * Many EM volumes (including our heart OME-TIFF sample) ship **no**
 * PhysicalSizeZ/Y/X. The mesh API then falls back to isotropic (1,1,1)
 * voxel spacing. A mito that is ~30 slices deep and ~800 px wide then
 * collapses to a paper-thin pancake after WORLD_SPAN normalisation
 * (30/800 ≈ 4% of the lateral span) — which is exactly the "thin layer"
 * look users report.
 *
 * Auto z-exaggeration is a *preview* convention: stretch z so the loaded
 * geometry's thickness is at least this fraction of its lateral extent.
 * (Manual 1×/2×/4×/8× multipliers were removed — always Auto.)
 */
const AUTO_MIN_Z_FRAC = 0.25;

/** Bounds for camera framing. A Solo target deliberately ignores every other
 * loaded mesh, including ones that are merely hidden rather than unloaded. */
export function framingBox(group: THREE.Group, labelId?: number | null): THREE.Box3 | null {
  const target = labelId != null
    ? group.children.find((child) => Number(child.name) === labelId)
    : group;
  if (!target) return null;
  const box = new THREE.Box3().setFromObject(target);
  return box.isEmpty() ? null : box;
}

/** Opacity of the other pinned labels while one is the 3D focus: enough to
 * see whether a neighbour touches or continues the focused label (the false
 * merge / false split check) without hiding the focused surface. */
export const GHOST_OPACITY = 0.15;

/**
 * Which pinned label to request at detail resolution (and protect from the
 * triangle budget). Normally the 3D focus; while Solo shows another label it
 * is the Solo target, so a large focus mesh can never crowd the only visible
 * label out of the scene. Without a focus nothing changes (Solo alone must
 * not refetch — see the coupling rule in AnnotationCanvas).
 */
export function meshDetailId(
  focusId: number | null,
  soloId: number | null | undefined,
  labelIds: readonly number[],
): number | null {
  if (focusId == null) return null;
  if (soloId != null && labelIds.includes(soloId)) return soloId;
  return focusId;
}

/** The 3D focus as it should be drawn: none while Solo shows a label or while
 * the focused label is hidden, so no visible label is left as a lone ghost. */
export function shownInspectId(
  inspectId: number | null | undefined,
  soloId: number | null | undefined,
  hiddenIds?: ReadonlySet<number>,
): number | null {
  if (inspectId == null || soloId != null || hiddenIds?.has(inspectId)) return null;
  return inspectId;
}

/** Draw `inspectId` solid and every other mesh as a translucent ghost, or
 * everything solid when there is no (loaded) focus. Returns whether the
 * focus was found. Material-only: no rebuild. */
export function applyInspectStyle(group: THREE.Group, inspectId: number | null | undefined, neighborIds?: Set<number>): boolean {
  const found = inspectId != null && group.children.some((child) => Number(child.name) === inspectId);
  for (const child of group.children) {
    if (!(child instanceof THREE.Mesh)) continue;
    const ghost = found && Number(child.name) !== inspectId;
    const materials = Array.isArray(child.material) ? child.material : [child.material];
    for (const material of materials) {
      material.transparent = ghost;
      material.opacity = ghost ? (neighborIds?.has(Number(child.name)) ? 0.55 : GHOST_OPACITY) : 1;
      material.depthWrite = !ghost;
      material.needsUpdate = true;
    }
    child.renderOrder = ghost ? 1 : 0;
  }
  return found;
}

/** Keep the browser's WebGL context restorable and expose lifecycle events to
 * React. Without preventDefault(), a lost context may be discarded forever. */
export function wireWebGLContextRecovery(
  canvas: HTMLCanvasElement,
  onLost: () => void,
  onRestored: () => void,
): () => void {
  const lost = (event: Event) => {
    event.preventDefault();
    onLost();
  };
  canvas.addEventListener("webglcontextlost", lost);
  canvas.addEventListener("webglcontextrestored", onRestored);
  return () => {
    canvas.removeEventListener("webglcontextlost", lost);
    canvas.removeEventListener("webglcontextrestored", onRestored);
  };
}

function effectiveVoxelZ(
  data: Pick<Labels3DMesh, "size" | "voxelSize">,
): { vz: number; vy: number; vx: number; boosted: boolean } {
  const [vz0, vy, vx] = data.voxelSize;
  const ez0 = data.size[0] * vz0;
  const ey = data.size[1] * vy;
  const ex = data.size[2] * vx;
  const lateral = Math.max(ex, ey, 1e-6);
  const target = lateral * AUTO_MIN_Z_FRAC;
  if (ez0 > 0 && ez0 < target) {
    return { vz: vz0 * (target / ez0), vy, vx, boosted: true };
  }
  return { vz: vz0, vy, vx, boosted: false };
}

type Voxel = { z: number; y: number; x: number };

// Marching-cubes vertices and 2D picks both use whole-volume voxel centers.
function meshWorldFrame(data: Pick<Labels3DMesh, "origin" | "size" | "voxelSize" | "neighborFocus">) {
  const { vz, vy, vx, boosted } = data.neighborFocus != null
    ? { vz: data.voxelSize[0], vy: data.voxelSize[1], vx: data.voxelSize[2], boosted: false }
    : effectiveVoxelZ(data);
  const [oz, oy, ox] = data.origin;
  const [nz, ny, nx] = data.size;
  const scale = WORLD_SPAN / Math.max(nz * vz, ny * vy, nx * vx, 1e-6);
  const position = (out: THREE.Vector3, z: number, y: number, x: number) => out.set(
    (x - ox - nx / 2) * vx * scale,
    -(y - oy - ny / 2) * vy * scale,
    (z - oz - nz / 2) * vz * scale,
  );
  return { position, boosted };
}

// 3D labels view: the backend meshes each label with marching cubes
// (`cellable_port/labels_3d.py`) and this renders the resulting triangle
// surfaces.
//
// **What makes this rebuild** (deliberately narrow — item B3): the pinned
// label set (`labelIds`) and an explicit `refreshKey` bump. Nothing else.
// Hiding/solo-ing/filtering labels in the Labels list only toggles
// `mesh.visible` on geometry that is already here — no refetch, no re-mesh.
// Z-scale changes rebuild client-side from the cached mesh payload only.
export default function Labels3DPanel({
  enabled = true,
  taskId,
  labelIds,
  refreshKey,
  neighborRevision,
  pickedVoxel,
  volumeShape,
  onClearPoint,
  hiddenIds: explicitHiddenIds,
  verifiedIds,
  hideVerified,
  focusLabelId,
  inspectId = null,
  onClearInspect,
  onEditFragment,
  onMergeNeighbor,
  mergeDisabled,
  swapped,
  onToggleSwap,
  fetchMesh = authedFetchLabels3DMesh,
}: {
  /** Delay WebGL + mesh work until the primary 2D plane has painted. */
  enabled?: boolean;
  taskId: number;
  /** The 3D pin set — the ONLY thing (besides `refreshKey`) that rebuilds. */
  labelIds: number[];
  refreshKey: number;
  neighborRevision?: number;
  pickedVoxel?: Voxel | null;
  volumeShape?: Voxel;
  onClearPoint?: () => void;
  /** Manual, region and Solo visibility restrictions. */
  hiddenIds?: ReadonlySet<number>;
  verifiedIds?: ReadonlySet<number>;
  hideVerified?: boolean;
  /** Solo target to frame without rebuilding. Null keeps the current camera. */
  focusLabelId?: number | null;
  /** The 3D focus: framed, meshed at detail resolution, drawn solid with the
   * other pinned labels as ghosts. */
  inspectId?: number | null;
  /** "Show all" in the header: leave the focus. */
  onClearInspect?: () => void;
  onEditFragment?: (id: number) => void;
  onMergeNeighbor?: (focus: number, neighbor: number) => Promise<boolean>;
  mergeDisabled?: boolean;
  swapped?: boolean;
  onToggleSwap?: () => void;
  /** Injected so the public share page fetches via the token endpoint. */
  fetchMesh?: (
    taskId: number,
    labelIds: number[],
    signal?: AbortSignal,
    detailIds?: number[],
    neighborsOf?: number,
  ) => Promise<Labels3DMesh>;
}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const groupRef = useRef<THREE.Group | null>(null);
  const frameGroupRef = useRef<(labelId?: number | null) => void>(() => undefined);
  const [phase, setPhase] = useState<"idle" | "fetching" | "building" | "empty" | "error">("empty");
  const [errorText, setErrorText] = useState<string | null>(null);
  const [stats, setStats] = useState<{ labels: number; triangles: number; truncated: number } | null>(
    null,
  );
  const [meshData, setMeshData] = useState<Labels3DMesh | null>(null);
  const world = useMemo(() => {
    if (meshData?.meshes.length) return meshWorldFrame(meshData);
    if (!volumeShape) return null;
    return meshWorldFrame({ origin: [0, 0, 0], size: [volumeShape.z, volumeShape.y, volumeShape.x], voxelSize: [1, 1, 1] });
  }, [meshData, volumeShape]);
  const placePoint = useRef<(position: THREE.Vector3 | null, bringIntoView: boolean) => void>(() => {});
  const lastPoint = useRef<Voxel | null>(null);
  const [zBoosted, setZBoosted] = useState(false);
  const [webglLost, setWebglLost] = useState(false);
  const [rendererEpoch, setRendererEpoch] = useState(0);

  // Stable identity for the pin set: a re-render that produces an equal-but-
  // new array must not re-trigger the (expensive) load effect.
  const idsKey = useMemo(() => [...labelIds].sort((a, b) => a - b).join(","), [labelIds]);
  // The focus only matters while it is pinned; then it is fetched in detail.
  const detailId = inspectId != null && labelIds.includes(inspectId) ? inspectId : null;
  const canInspectNeighbors = neighborRevision !== undefined;
  const filteredFocus = !canInspectNeighbors && hideVerified && detailId != null && verifiedIds?.has(detailId);
  const shownFocusId = shownInspectId(filteredFocus ? null : detailId, focusLabelId, explicitHiddenIds);
  /** What the camera frames after a rebuild: Solo wins, then the 3D focus. */
  const frameTarget = focusLabelId ?? shownFocusId;
  const frameTargetRef = useRef(frameTarget);
  frameTargetRef.current = frameTarget;
  const fetchDetailId = meshDetailId(detailId, focusLabelId, labelIds);
  const [nearby, setNearby] = useState(true);
  const [pair, setPair] = useState<{focus: number; id: number} | null>(null);
  const neighborFocus = nearby && neighborRevision !== undefined && fetchDetailId === detailId ? detailId : null;
  const searchRevision = neighborFocus == null ? 0 : neighborRevision;
  const neighbors = useMemo(() => meshData?.neighborFocus === shownFocusId && shownFocusId != null && nearby
    ? meshData.neighbors ?? [] : [], [meshData, shownFocusId, nearby]);
  const neighborIds = useMemo(() => new Set(neighbors.map(n => n.id)), [neighbors]);
  const hiddenIds = useMemo(() => {
    if (!hideVerified || !verifiedIds) return explicitHiddenIds;
    const hidden = new Set(explicitHiddenIds);
    for (const id of verifiedIds) {
      if (canInspectNeighbors && (id === shownFocusId || neighborIds.has(id))) continue;
      hidden.add(id);
    }
    return hidden;
  }, [explicitHiddenIds, verifiedIds, hideVerified, canInspectNeighbors, shownFocusId, neighborIds]);
  const pairId = pair && pair.focus === shownFocusId && neighborIds.has(pair.id) && !hiddenIds?.has(pair.id)
    ? pair.id : null;
  useEffect(() => setPair(null), [taskId, shownFocusId]);
  const visibleIds = useMemo(() => {
    const inspecting = canInspectNeighbors && shownFocusId != null;
    const ids = new Set(inspecting ? [shownFocusId] : labelIds);
    if (inspecting && pairId != null) ids.add(pairId);
    for (const id of ids) {
      if (hiddenIds?.has(id) || (focusLabelId != null && id !== focusLabelId)) ids.delete(id);
    }
    return ids;
  }, [canInspectNeighbors, shownFocusId, labelIds, pairId, hiddenIds, focusLabelId]);
  const visibleIdsRef = useRef(visibleIds);
  visibleIdsRef.current = visibleIds;
  const shownFocusIdRef = useRef(shownFocusId);
  shownFocusIdRef.current = shownFocusId;

  // Scene / camera / renderer — once per mount (layout so groupRef is ready
  // before the fetch effect below runs on the same commit).
  useLayoutEffect(() => {
    if (!enabled) return;
    const el = containerRef.current;
    if (!el) return;

    const scene = new THREE.Scene();
    scene.background = new THREE.Color(0x0b0d10);
    const camera = new THREE.PerspectiveCamera(45, 1, 0.5, 20000);
    camera.position.set(WORLD_SPAN * 1.5, WORLD_SPAN * 1.1, WORLD_SPAN * 1.5);
    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true });
    } catch {
      setWebglLost(true);
      return;
    }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    el.appendChild(renderer.domElement);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;

    // A screen-sized reticle stays legible on both sides of an opaque surface.
    const point = createVoxelReticle();
    scene.add(point);
    placePoint.current = (position, bringIntoView) => {
      point.visible = position != null;
      if (!position) return;
      point.position.copy(position);
      if (!bringIntoView) return;
      camera.updateMatrixWorld();
      const projected = position.clone().project(camera);
      if (Math.abs(projected.x) < 0.96 && Math.abs(projected.y) < 0.96 && Math.abs(projected.z) < 1) return;
      camera.position.add(position).sub(controls.target);
      controls.target.copy(position);
      controls.update();
    };

    // Three lights, not one: a surface lit from a single direction reads as a
    // flat silhouette. Key + fill from opposite sides + a sky/ground hemisphere
    // is what makes the curvature of a mitochondrion legible.
    const key = new THREE.DirectionalLight(0xffffff, 1.0);
    key.position.set(1, 1.4, 0.8);
    scene.add(key);
    const fill = new THREE.DirectionalLight(0x93c5fd, 0.35);
    fill.position.set(-1, -0.6, -0.9);
    scene.add(fill);
    scene.add(new THREE.HemisphereLight(0xdbeafe, 0x0b0d10, 0.55));
    // No floor grid: it cut through labels and cluttered merge/split checks.

    const group = new THREE.Group();
    scene.add(group);
    groupRef.current = group;

    /** Point the camera at one label, or at everything currently loaded. */
    frameGroupRef.current = (labelId) => {
      const box = framingBox(group, labelId);
      if (!box) return;
      const center = box.getCenter(new THREE.Vector3());
      const radius = Math.max(box.getSize(new THREE.Vector3()).length() / 2, 1);
      const dist = radius / Math.sin((camera.fov * Math.PI) / 360);
      controls.target.copy(center);
      camera.position.copy(center).add(new THREE.Vector3(0.8, 0.6, 1).normalize().multiplyScalar(dist * 1.25));
      camera.near = Math.max(dist / 500, 0.1);
      camera.far = dist * 50;
      camera.updateProjectionMatrix();
      controls.update();
    };

    let frame = 0;
    let running = true;
    const resize = () => {
      const w = el.clientWidth || 1;
      const h = el.clientHeight || 1;
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      renderer.setSize(w, h, false);
    };
    const ro = new ResizeObserver(resize);
    ro.observe(el);
    resize();

    const tick = () => {
      if (!running) return;
      frame = requestAnimationFrame(tick);
      controls.update();
      renderer.render(scene, camera);
    };
    const unwireContext = wireWebGLContextRecovery(
      renderer.domElement,
      () => {
        running = false;
        cancelAnimationFrame(frame);
        setWebglLost(true);
      },
      () => {
        setWebglLost(false);
        setRendererEpoch((value) => value + 1);
      },
    );
    tick();

    return () => {
      running = false;
      cancelAnimationFrame(frame);
      unwireContext();
      ro.disconnect();
      placePoint.current = () => {};
      point.geometry.dispose();
      point.material.dispose();
      point.material.map?.dispose();
      controls.dispose();
      renderer.dispose();
      frameGroupRef.current = () => undefined;
      groupRef.current = null;
      if (renderer.domElement.parentNode === el) el.removeChild(renderer.domElement);
    };
  }, [enabled, rendererEpoch]);

  // Fetch mesh payload. Z-scale does NOT belong here — changing it must not
  // re-hit the expensive server mesher.
  useEffect(() => {
    if (!enabled) return;
    const ids = idsKey === "" ? [] : idsKey.split(",").map(Number);
    let cancelled = false;
    const controller = new AbortController();

    const load = async () => {
      if (ids.length === 0) {
        if (!cancelled) {
          setMeshData(null);
          setPhase("empty");
          setStats(null);
          setErrorText(null);
          setZBoosted(false);
        }
        return;
      }
      setPhase("fetching");
      setErrorText(null);
      try {
        const detail = fetchDetailId != null ? [fetchDetailId] : undefined;
        const data = neighborFocus != null
          ? await fetchMesh(taskId, ids, controller.signal, detail, neighborFocus)
          : await fetchMesh(taskId, ids, controller.signal, detail);
        if (cancelled) return;
        setMeshData(data);
      } catch (e) {
        if (e instanceof DOMException && e.name === "AbortError") return;
        if (cancelled) return;
        setMeshData(null);
        setPhase("error");
        setErrorText(e instanceof Error ? e.message : "3D preview failed");
      }
    };
    void load();
    return () => {
      cancelled = true;
      controller.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, taskId, idsKey, refreshKey, fetchDetailId, neighborFocus, searchRevision]);

  // Build / rebuild Three.js meshes from the cached payload + current Z scale.
  useEffect(() => {
    const group = groupRef.current;
    if (!group) return;
    let cancelled = false;

    const clearGroup = () => {
      while (group.children.length) {
        const child = group.children.pop()!;
        group.remove(child);
        if (child instanceof THREE.Mesh) {
          child.geometry.dispose();
          const mat = child.material;
          if (Array.isArray(mat)) mat.forEach((m) => m.dispose());
          else mat.dispose();
        }
      }
    };

    const yieldFrame = () => new Promise<void>((r) => requestAnimationFrame(() => r()));

    const addMeshes = async (data: Labels3DMesh) => {
      let triangles = 0;
      const frame = meshWorldFrame(data);
      setZBoosted(frame.boosted);
      const buildPositions = (verts: Float32Array): Float32Array => {
        const out = new Float32Array(verts.length);
        const v = new THREE.Vector3();
        for (let i = 0; i < verts.length; i += 3) {
          frame.position(v, verts[i], verts[i + 1], verts[i + 2]).toArray(out, i);
        }
        return out;
      };
      for (let i = 0; i < data.meshes.length; i++) {
        if (cancelled) return { labels: 0, triangles: 0 };
        const m = data.meshes[i];
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute("position", new THREE.BufferAttribute(buildPositions(m.vertices), 3));
        geometry.setIndex(new THREE.BufferAttribute(m.indices, 1));
        geometry.computeVertexNormals();
        const [r, g, b] = labelColor(m.id);
        const material = new THREE.MeshStandardMaterial({
          color: new THREE.Color(r / 255, g / 255, b / 255),
          roughness: 0.55,
          metalness: 0.05,
          side: THREE.DoubleSide,
        });
        const mesh = new THREE.Mesh(geometry, material);
        mesh.name = String(m.id);
        mesh.visible = visibleIdsRef.current.has(m.id);
        group.add(mesh);
        triangles += m.indices.length / 3;
        if (i % 4 === 3) await yieldFrame();
      }
      return { labels: data.meshes.length, triangles };
    };

    const build = async () => {
      if (!meshData) {
        clearGroup();
        return;
      }
      if (meshData.meshes.length === 0) {
        clearGroup();
        setPhase("empty");
        setStats(null);
        setZBoosted(false);
        return;
      }
      setPhase("building");
      clearGroup();
      const built = await addMeshes(meshData);
      if (cancelled) return;
      setStats({ ...built, truncated: meshData.truncated });
      setPhase("idle");
      applyInspectStyle(group, shownFocusIdRef.current);
      frameGroupRef.current(frameTargetRef.current);
    };
    void build();
    return () => {
      cancelled = true;
    };
  }, [meshData, rendererEpoch]);

  // Visibility only — hiding a pinned label in the Labels list must not cost
  // a refetch or a re-mesh (item B3).
  useEffect(() => {
    const group = groupRef.current;
    if (!group) return;
    for (const child of group.children) {
      child.visible = visibleIds.has(Number(child.name));
    }
  }, [visibleIds, stats]);

  // Entering or changing Solo is a camera action as well as a visibility
  // action. Frame the already-loaded mesh directly: no refetch or remesh.
  // Clearing Solo intentionally keeps the current camera to avoid a jarring
  // jump back to the multi-label overview.
  useEffect(() => {
    if (focusLabelId == null || focusLabelId < 1) return;
    frameGroupRef.current(focusLabelId);
  }, [focusLabelId, stats]);

  // The 3D focus restyles loaded meshes at once (the detail mesh replaces the
  // coarse one when it arrives and is framed by the rebuild above).
  useEffect(() => {
    const group = groupRef.current;
    if (!group) return;
    applyInspectStyle(group, shownFocusId, neighborIds);
  }, [shownFocusId, stats, neighborIds]);
  useEffect(() => {
    if (shownFocusId != null) frameGroupRef.current(shownFocusId);
  }, [shownFocusId, stats]);

  useEffect(() => {
    const position = pickedVoxel && world
      ? world.position(new THREE.Vector3(), pickedVoxel.z, pickedVoxel.y, pickedVoxel.x) : null;
    placePoint.current(position, pickedVoxel != null && pickedVoxel !== lastPoint.current);
    lastPoint.current = pickedVoxel ?? null;
  }, [enabled, pickedVoxel, world, rendererEpoch]);

  const showAll = () => {
    const group = groupRef.current;
    if (group) applyInspectStyle(group, null);
    frameGroupRef.current(focusLabelId ?? null);
    onClearInspect?.();
  };

  const statusText =
    !enabled
      ? "Waiting for 2D…"
      : webglLost
      ? "3D renderer lost — Retry"
      : phase === "fetching"
      ? "Meshing on server…"
      : phase === "building"
        ? "Building surfaces…"
        : phase === "empty"
          ? "No labels pinned"
          : phase === "error"
            ? errorText ?? "3D preview failed"
            : stats
              ? `${stats.labels} label(s) loaded · ${stats.triangles.toLocaleString()} tris` +
                (stats.truncated ? ` · ${stats.truncated} not shown` : "") +
                (zBoosted ? " · z↑" : "")
              : "No labels pinned";

  return (
    <div className="card labels-3d-panel">
      <div className="row spread labels-3d-header">
        <h3 style={{ margin: 0 }}>3D Labels</h3>
        <span className={`muted labels-3d-status${phase === "error" || webglLost ? " labels-3d-status-error" : ""}`}>
          {statusText}
        </span>
        {webglLost && (
          <button
            type="button"
            className="secondary"
            onClick={() => {
              setWebglLost(false);
              setRendererEpoch((value) => value + 1);
            }}
          >
            Retry
          </button>
        )}
        {onToggleSwap && (
          <button
            type="button"
            className="secondary labels-3d-swap"
            title={
              swapped
                ? "Swap back — restore the editable 2D canvas to the center"
                : "Swap — enlarge 3D (2D editing pauses until you swap back)"
            }
            onClick={onToggleSwap}
          >
            Swap
          </button>
        )}
      </div>
      {shownFocusId != null && (
        // Own row, not the header: the header must keep Swap visible even in
        // the narrowest dock.
        <div
          className="labels-3d-focus-chip"
          title="Focused label, centered and meshed in detail"
        >
          <span className="labels-3d-focus-label">Focus #{shownFocusId}{verifiedIds?.has(shownFocusId) && <span title="Verified"> ✓</span>}</span>
          {onEditFragment && !verifiedIds?.has(shownFocusId) && <button type="button" className="secondary labels-3d-swap" onClick={() => onEditFragment(shownFocusId)}>Edit fragments</button>}
          {onClearInspect && (
            <button type="button" className="secondary labels-3d-swap" onClick={showAll}>
              Show all
            </button>
          )}
        </div>
      )}
      {shownFocusId != null && neighborRevision !== undefined && <div className="labels-3d-neighbors">
        <label title="List nearby saved instances. Click a label to show it alongside the focus, or click again to hide it.">
          <input type="checkbox" checked={nearby} onChange={e => { setNearby(e.target.checked); setPair(null); }} /> Neighbors
        </label>
        {nearby && phase === "idle" && meshData?.neighborFocus === shownFocusId && (
          neighbors.length ? neighbors.map(({id, distance}) =>
            <button key={id} type="button" className="secondary labels-3d-swap" aria-pressed={pairId === id}
              disabled={hiddenIds?.has(id) || !meshData.meshes.some(m => m.id === id)}
              title={`Compare with #${id}${verifiedIds?.has(id) ? " (verified)" : ""} · nearest voxel centers ${distance.toFixed(1)} shortest-axis voxels apart`}
              onClick={() => setPair(pairId === id ? null : {focus:shownFocusId,id})}>
              <span className="neighbor-swatch" style={{backgroundColor:labelColorCss(id)}} /> #{id}{verifiedIds?.has(id) && <span aria-label="verified"> ✓</span>}
            </button>) : <span>No neighbors within 8 voxels</span>)}
        {pairId != null && phase === "idle" && onMergeNeighbor && <button type="button" className="secondary"
          disabled={mergeDisabled || verifiedIds?.has(shownFocusId) || verifiedIds?.has(pairId)}
          title={verifiedIds?.has(shownFocusId) || verifiedIds?.has(pairId) ? "Unverify the locked label before merging." : "Merge both whole instances into the focused ID in the draft. Save to update the 3D mesh."}
          onClick={async () => {
            if (await onMergeNeighbor(shownFocusId, pairId)) setPair(null);
          }}>Merge #{pairId} into #{shownFocusId}</button>}
      </div>}
      {pickedVoxel && <div className="labels-3d-focus-chip" title="Voxel coordinates, counted from zero">
        <span>2D pick · X {pickedVoxel.x} · Y {pickedVoxel.y} · Z {pickedVoxel.z}</span>
        <button type="button" className="secondary labels-3d-swap" onClick={onClearPoint}>Clear point</button>
      </div>}
      <div ref={containerRef} className="labels-3d-view" />
    </div>
  );
}
