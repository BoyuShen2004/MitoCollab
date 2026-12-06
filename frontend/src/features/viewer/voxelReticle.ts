import * as THREE from "three";

/** Fixed-size marker visible through a selected instance. */
export function createVoxelReticle() {
  const icon = document.createElement("canvas");
  icon.width = icon.height = 48;
  const ctx = icon.getContext("2d")!;
  ctx.beginPath();
  ctx.arc(24, 24, 11, 0, 2 * Math.PI);
  for (const [x, y] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
    ctx.moveTo(24 + 5*x, 24 + 5*y);
    ctx.lineTo(24 + 21*x, 24 + 21*y);
  }
  ctx.strokeStyle = "#171717"; ctx.lineWidth = 7; ctx.stroke();
  ctx.strokeStyle = "#ffe34d"; ctx.lineWidth = 3; ctx.stroke();
  const texture = new THREE.CanvasTexture(icon);
  const point = new THREE.Points(
    new THREE.BufferGeometry().setAttribute("position", new THREE.Float32BufferAttribute([0, 0, 0], 3)),
    new THREE.PointsMaterial({ map: texture, size: 24, sizeAttenuation: false, transparent: true, depthTest: false, depthWrite: false }),
  );
  point.name = "2D pick";
  point.renderOrder = 10;
  point.visible = false;
  return point;
}
