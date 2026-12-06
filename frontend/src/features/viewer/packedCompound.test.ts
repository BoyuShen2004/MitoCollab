import { describe, expect, it } from "vitest";
import { packRaster, unpackRaster, packCompoundEdits, unpackCompoundEdits } from "./packedCompound";

describe("lossless packed compound history", () => {
  it("compresses label regions and preserves signed 32-bit IDs", () => {
    const ids = new Int32Array(4096);
    ids.fill(2147483647, 10, 300);
    ids.fill(-2147483648, 500, 900);
    const packed = packRaster(ids);
    expect(packed.encoding).toBe("rle");
    expect(packed.data.byteLength).toBeLessThan(ids.byteLength / 100);
    expect(unpackRaster(packed)).toEqual(ids);
  });

  it("uses detached raw storage when runs would cost more", () => {
    const ids = Int32Array.from({ length: 257 }, (_, i) => i % 2);
    const expected = ids.slice();
    const packed = packRaster(ids);
    expect(packed.encoding).toBe("raw");
    expect(packed.data.byteLength).toBe(ids.byteLength);
    ids.fill(9);
    expect(unpackRaster(packed)).toEqual(expected);
    unpackRaster(packed).fill(8);
    expect(unpackRaster(packed)).toEqual(expected);
  });

  it("round-trips empty, singleton and varied planes without growing storage", () => {
    let seed = 17;
    for (const length of [0, 1, 2, 3, 32, 1023]) {
      const ids = Int32Array.from({ length }, () => {
        seed = (Math.imul(seed, 1664525) + 1013904223) | 0;
        return seed;
      });
      const packed = packRaster(ids);
      expect(unpackRaster(packed)).toEqual(ids);
      expect(packed.data.byteLength).toBeLessThanOrEqual(ids.byteLength);
    }
  });

  it("drops no-op planes and keeps changed plane indices", () => {
    const edits = [
      { index: 2, before: new Int32Array([0, 1]), after: new Int32Array([0, 1]) },
      { index: 9, before: new Int32Array([0, 1]), after: new Int32Array([7, 1]) },
    ];
    expect(unpackCompoundEdits(packCompoundEdits(edits))).toEqual([edits[1]]);
    expect(() => packCompoundEdits([{ index: 0, before: new Int32Array(2), after: new Int32Array(3) }])).toThrow(/shape/);
  });
});
