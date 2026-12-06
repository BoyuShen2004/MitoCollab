import { describe, expect, it } from "vitest";
import * as THREE from "three";
import {
  applyInspectStyle,
  framingBox,
  GHOST_OPACITY,
  meshDetailId,
  shownInspectId,
  wireWebGLContextRecovery,
} from "./Labels3DPanel";

function labelMesh(id: number, x: number) {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(2, 2, 2), new THREE.MeshStandardMaterial());
  mesh.name = String(id);
  mesh.position.set(x, 0, 0);
  return mesh;
}

describe("Labels3DPanel camera framing", () => {
  it("frames the soloed edge mesh instead of the loaded multi-label group", () => {
    const group = new THREE.Group();
    group.add(labelMesh(1, -50), labelMesh(2, 0), labelMesh(3, 80));

    const allCenter = framingBox(group)?.getCenter(new THREE.Vector3());
    const soloCenter = framingBox(group, 3)?.getCenter(new THREE.Vector3());

    expect(allCenter?.x).toBeCloseTo(15);
    expect(soloCenter?.x).toBeCloseTo(80);
  });

  it("does not fall back to all labels when the requested mesh is not loaded", () => {
    const group = new THREE.Group();
    group.add(labelMesh(1, 0));

    expect(framingBox(group, 9)).toBeNull();
  });
});

describe("Labels3DPanel WebGL recovery", () => {
  it("prevents permanent context loss and wires restore", () => {
    const canvas = document.createElement("canvas");
    let lost = 0;
    let restored = 0;
    const unwire = wireWebGLContextRecovery(
      canvas,
      () => { lost += 1; },
      () => { restored += 1; },
    );

    const loss = new Event("webglcontextlost", { cancelable: true });
    canvas.dispatchEvent(loss);
    canvas.dispatchEvent(new Event("webglcontextrestored"));
    expect(loss.defaultPrevented).toBe(true);
    expect(lost).toBe(1);
    expect(restored).toBe(1);

    unwire();
    canvas.dispatchEvent(new Event("webglcontextlost", { cancelable: true }));
    expect(lost).toBe(1);
  });
});

describe("Labels3DPanel 3D focus styling", () => {
  const material = (group: THREE.Group, id: number) =>
    (group.children.find((child) => child.name === String(id)) as THREE.Mesh).material as THREE.MeshStandardMaterial;

  it("draws the focused label solid and the other pinned labels as ghosts", () => {
    const group = new THREE.Group();
    group.add(labelMesh(1, -50), labelMesh(2, 0), labelMesh(3, 80));
    expect(applyInspectStyle(group, 2)).toBe(true);
    expect(material(group, 2).opacity).toBe(1);
    expect(material(group, 2).transparent).toBe(false);
    expect(material(group, 2).depthWrite).toBe(true);
    for (const id of [1, 3]) {
      expect(material(group, id).opacity).toBe(GHOST_OPACITY);
      expect(material(group, id).transparent).toBe(true);
      expect(material(group, id).depthWrite).toBe(false);
    }
  });

  it("restores every label when the focus is cleared or not loaded", () => {
    const group = new THREE.Group();
    group.add(labelMesh(1, 0), labelMesh(2, 10));
    applyInspectStyle(group, 1);
    expect(applyInspectStyle(group, null)).toBe(false);
    expect([material(group, 1).opacity, material(group, 2).opacity]).toEqual([1, 1]);
    applyInspectStyle(group, 1);
    // A focus id with no loaded mesh must not ghost everything.
    expect(applyInspectStyle(group, 99)).toBe(false);
    expect([material(group, 1).opacity, material(group, 2).opacity]).toEqual([1, 1]);
  });
});

describe("shownInspectId", () => {
  it("shows the focus normally", () => {
    expect(shownInspectId(7, null, new Set())).toBe(7);
  });

  it("is suspended while Solo shows a label (Solo wins framing and styling)", () => {
    expect(shownInspectId(7, 9)).toBeNull();
    expect(shownInspectId(7, 7)).toBeNull();
  });

  it("is suspended while the focused label is hidden", () => {
    expect(shownInspectId(7, null, new Set([7]))).toBeNull();
    expect(shownInspectId(7, null, new Set([3]))).toBe(7);
  });

  it("is empty without a focus", () => {
    expect(shownInspectId(null, null)).toBeNull();
  });
});

describe("meshDetailId", () => {
  it("requests the focus in detail", () => {
    expect(meshDetailId(7, null, [5, 7])).toBe(7);
  });

  it("protects the Solo target instead while Solo shows another pinned label", () => {
    expect(meshDetailId(7, 5, [5, 7])).toBe(5);
  });

  it("keeps the focus when the Solo target is not loaded", () => {
    expect(meshDetailId(7, 9, [5, 7])).toBe(7);
  });

  it("does not ask for detail (or refetch) for Solo without a focus", () => {
    expect(meshDetailId(null, 5, [5, 7])).toBeNull();
  });
});
