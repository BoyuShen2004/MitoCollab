// A small, boxed edit on the displayed label plane. Coordinates are inclusive.
export type RepairBox = { x0: number; y0: number; x1: number; y1: number };

export function cropLabels(plane: Int32Array, stride: number, box: RepairBox) {
  const width = box.x1 - box.x0 + 1;
  const crop = new Int32Array(width * (box.y1 - box.y0 + 1));
  for (let y = box.y0; y <= box.y1; y++) {
    const start = y * stride + box.x0;
    crop.set(plane.subarray(start, start + width), (y - box.y0) * width);
  }
  return crop;
}

export interface RepairCandidate {
  from: number;
  to: number;
  pixels: number[];
}

// Look for a short run of source pixels bracketed by the same destination
// on both sides. Directional support keeps a straight interface stationary.
export function findRepairs(ids: Int32Array, width: number, active: number,
  allowed: Uint8Array, blocked: ReadonlySet<number>): RepairCandidate[] {
  if (active <= 0 || blocked.has(active)) return [];
  const height = ids.length / width;
  const changes = new Map<number, number>();
  const seeds = new Set<number>();
  const directions = [[1, 0], [0, 1], [1, 1], [-1, 1]];

  for (let y = 1; y < height - 1; y++) for (let x = 1; x < width - 1; x++) {
    const i = y * width + x, from = ids[i];
    if (from <= 0 || !allowed[i] || blocked.has(from)) continue;
    const brackets = new Map<number, number>();
    for (const [dx, dy] of directions) {
      const ends: number[] = [];
      let runLength = 1;
      for (const sign of [-1, 1]) {
        for (let d = 1; d <= 4; d++) {
          const sx = x + dx * sign * d, sy = y + dy * sign * d;
          if (sx < 0 || sx >= width || sy < 0 || sy >= height) break;
          const id = ids[sy * width + sx];
          if (id !== from) { ends.push(id); runLength += d - 1; break; }
        }
      }
      if (ends.length !== 2 || ends[0] !== ends[1] || runLength > 4) continue;
      const to = ends[0];
      if (to <= 0 || blocked.has(to) || (from !== active && to !== active)) continue;
      brackets.set(to, (brackets.get(to) ?? 0) + 1);
    }
    if (brackets.size !== 1) continue;
    const [[to, support]] = brackets;
    let source = 0, target = 0, other = 0;
    for (let dy = -4; dy <= 4; dy++) for (let dx = -4; dx <= 4; dx++) {
      if (dx*dx + dy*dy > 16 || x+dx < 0 || x+dx >= width || y+dy < 0 || y+dy >= height) continue;
      const id = ids[(y+dy)*width+x+dx];
      if (id === from) source++;
      else if (id === to) target++;
      else other++;
    }
    const sides = [ids[i-1], ids[i+1], ids[i-width], ids[i+width]];
    const surrounded = sides.filter(id => id === to).length >= 3;
    if (surrounded || (!other && (support >= 2 ? target > source : target >= 2*source))) {
      changes.set(i, to);
      seeds.add(i);
    } else if (!other && 4 * target >= 3 * source && sides.includes(to)) {
      // Include the base of a spur only when it connects to a stronger seed.
      changes.set(i, to);
    }
  }
  const candidates: RepairCandidate[] = [];
  for (const [start, to] of changes) {
    const from = ids[start], pixels = [start];
    changes.delete(start);
    for (let n = 0; n < pixels.length; n++) {
      const i = pixels[n];
      for (const offset of [-width-1, -width, -width+1, -1, 1, width-1, width, width+1]) {
        const j = i + offset;
        if (changes.get(j) === to && ids[j] === from) {
          changes.delete(j); pixels.push(j);
        }
      }
    }
    if (pixels.length <= 96 && pixels.some(i => seeds.has(i))) candidates.push({from, to, pixels});
  }
  return candidates.sort((a,b) => b.pixels.length - a.pixels.length);
}
