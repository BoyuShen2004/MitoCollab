/** Lossless full-plane history, stored as typed RLE when smaller than raw. */
export type CompoundSliceEdit = { index: number; before: Int32Array; after: Int32Array };
export type PackedRaster = { length: number; encoding: "raw" | "rle"; data: Int32Array };
export type PackedCompoundSliceEdit = { index: number; before: PackedRaster; after: PackedRaster };

export function packRaster(ids: Int32Array): PackedRaster {
  let runs = ids.length ? 1 : 0;
  for (let i = 1; i < ids.length; i++) {
    if (ids[i] !== ids[i - 1]) runs++;
    // Run count cannot decrease: avoid a second pass and an oversized encoding
    // for checkerboards/noisy planes. Always detach from caller-owned buffers.
    if (runs * 2 >= ids.length) return { length: ids.length, encoding: "raw", data: ids.slice() };
  }
  if (runs * 2 >= ids.length) return { length: ids.length, encoding: "raw", data: ids.slice() };
  const data = new Int32Array(runs * 2);
  let start = 0, out = 0;
  for (let i = 1; i <= ids.length; i++) {
    if (i === ids.length || ids[i] !== ids[start]) {
      data[out++] = ids[start];
      data[out++] = i - start;
      start = i;
    }
  }
  return { length: ids.length, encoding: "rle", data };
}

export function unpackRaster(packed: PackedRaster): Int32Array {
  if (packed.encoding === "raw") return packed.data.slice();
  const ids = new Int32Array(packed.length);
  let offset = 0;
  for (let i = 0; i < packed.data.length; i += 2) {
    const end = offset + packed.data[i + 1];
    ids.fill(packed.data[i], offset, end);
    offset = end;
  }
  return ids;
}

export function packCompoundEdits(edits: CompoundSliceEdit[]): PackedCompoundSliceEdit[] {
  return edits.filter(({ before, after }) => {
    if (before.length !== after.length) throw new Error("Compound history plane shape changed.");
    for (let i = 0; i < before.length; i++) if (before[i] !== after[i]) return true;
    return false;
  }).map(({ index, before, after }) => ({ index, before: packRaster(before), after: packRaster(after) }));
}

export function unpackCompoundEdits(edits: PackedCompoundSliceEdit[]): CompoundSliceEdit[] {
  return edits.map(({ index, before, after }) => ({ index, before: unpackRaster(before), after: unpackRaster(after) }));
}

export function compoundBytes(edits: PackedCompoundSliceEdit[]): number {
  return edits.reduce((sum, edit) => sum + edit.before.data.byteLength + edit.after.data.byteLength, 0);
}
