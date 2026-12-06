import * as THREE from "three";
import type { PreviewVoxels } from "../../api/viewer";

// Draw the grid planes on each axis. A fragment survives exactly where the
// nearer cell is empty and the farther cell is occupied. Internal faces never
// separate the sides of a split. All coordinates match manual_partition.
const vertexShader = `
uniform ivec3 dims;
uniform vec3 spacing;
uniform int axis;
out vec3 cellPosition;
flat out int layer;
void main() {
  int u = (axis + 1) % 3, v = (axis + 2) % 3;
  vec3 localEye = cameraPosition * vec3(1., -1., 1.);
  bool reverse = localEye[axis] > 0.5 * float(dims[axis]-1) * spacing[axis];
  layer = reverse ? dims[axis] - gl_InstanceID : gl_InstanceID;
  cellPosition = vec3(0.0);
  cellPosition[axis] = float(layer);
  cellPosition[u] = position.x * float(dims[u]);
  cellPosition[v] = position.y * float(dims[v]);
  vec3 world = (cellPosition - 0.5) * spacing;
  gl_Position = projectionMatrix * modelViewMatrix * vec4(world, 1.0);
}`;

const fragmentShader = `
precision highp usampler2D;
uniform usampler2D labels;
uniform int rowWidth;
uniform ivec3 dims;
uniform vec3 spacing;
uniform int axis;
in vec3 cellPosition;
flat in int layer;
out vec4 pixel;
uint labelAt(ivec3 p) {
  if (any(lessThan(p, ivec3(0))) || any(greaterThanEqual(p, dims))) return 0u;
  int i = (p.z * dims.y + p.y) * dims.x + p.x;
  int b = i / 4;
  uint packedByte = texelFetch(labels, ivec2(b % rowWidth, b / rowWidth), 0).r;
  return (packedByte >> uint((i % 4)*2)) & 3u;
}
float occupied(ivec3 p) { return labelAt(p) == 0u ? 0.0 : 1.0; }
void main() {
  ivec3 high = ivec3(floor(cellPosition));
  high[axis] = layer;
  ivec3 low = high;
  low[axis] -= 1;
  vec3 localEye = cameraPosition * vec3(1., -1., 1.);
  bool above = localEye[axis] > (float(layer)-0.5) * spacing[axis];
  ivec3 cell = above ? low : high;
  uint id = labelAt(cell);
  if (id == 0u || labelAt(above ? high : low) != 0u) discard;
  vec3 face = vec3(0.0);
  face[axis] = above ? 1.0 : -1.0;
  // Local occupancy affects lighting only; silhouettes remain voxel-exact.
  vec3 grad = vec3(occupied(cell-ivec3(1,0,0))-occupied(cell+ivec3(1,0,0)),
                   occupied(cell-ivec3(0,1,0))-occupied(cell+ivec3(0,1,0)),
                   occupied(cell-ivec3(0,0,1))-occupied(cell+ivec3(0,0,1))) / spacing;
  vec3 normal = normalize(mat3(viewMatrix) * ((face + grad) * vec3(1., -1., 1.)));
  float intensity = 0.53 + 0.47 * max(0.0, dot(normal, normalize(vec3(-0.35,0.6,1.0))));
  vec3 color = id == 1u ? vec3(0.25,0.84,0.81) : vec3(1.0,0.65,0.29);
  pixel = vec4(color * intensity, 1.0);
}`;

export function voxelSurface(grid: PreviewVoxels, maxTextureSize: number) {
  const [z, y, x] = grid.shape;
  const binary = atob(grid.data);
  if (binary.length !== Math.ceil(x*y*z/4)) throw new Error("Invalid 3D label grid.");
  const width = Math.min(maxTextureSize, binary.length);
  const height = Math.ceil(binary.length / width);
  const data = new Uint8Array(width * height);
  for (let i = 0; i < binary.length; i++) data[i] = binary.charCodeAt(i);
  const texture = new THREE.DataTexture(data, width, height, THREE.RedIntegerFormat, THREE.UnsignedByteType);
  texture.internalFormat = "R8UI";
  texture.needsUpdate = true;
  const [sz, sy, sx] = grid.spacing;
  const step = new THREE.Vector3(sx, sy, sz).divideScalar(Math.min(sx, sy, sz));
  const dims = new THREE.Vector3(x, y, z);
  const min = step.clone().multiplyScalar(-0.5);
  const bounds = new THREE.Box3(min, dims.clone().multiply(step).add(min));
  const group = new THREE.Group();
  for (let axis = 0; axis < 3; axis++) {
    const geom = new THREE.InstancedBufferGeometry();
    geom.setAttribute("position", new THREE.Float32BufferAttribute([0,0,0, 1,0,0, 1,1,0, 0,1,0], 3));
    geom.setIndex([0,1,2, 0,2,3]);
    geom.instanceCount = dims.getComponent(axis) + 1;
    geom.boundingBox = bounds;
    geom.boundingSphere = bounds.getBoundingSphere(new THREE.Sphere());
    const material = new THREE.ShaderMaterial({
      glslVersion: THREE.GLSL3, vertexShader, fragmentShader, side: THREE.DoubleSide,
      uniforms: { labels: {value:texture}, rowWidth: {value:width}, axis: {value:axis},
        dims: {value:[x,y,z]}, spacing: {value:step} },
    });
    group.add(new THREE.Mesh(geom, material));
  }
  group.userData.releaseMaterials = () => {
    texture.dispose();
    for (const obj of group.children) (obj as THREE.Mesh<THREE.BufferGeometry,THREE.ShaderMaterial>).material.dispose();
  };
  return group;
}
