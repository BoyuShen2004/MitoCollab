import { afterEach, describe, expect, it, vi } from "vitest";
import type { VolumeMeta } from "../../api/viewer";
import {
  ChunkRenderedImageSource,
  IMAGE_LAYER_CACHE_BYTES,
  IMAGE_LAYER_CACHE_BYTES_LOW,
  IMAGE_LAYER_CACHE_BYTES_MEDIUM,
  imageLayerCacheBytes,
} from "./chunkRenderedImageSource";

const base = {
  volumeId: 1,
  deployment: "http://localhost",
  authorizationScope: "user:1",
  meta: {} as VolumeMeta,
};

function limitFor(options: Partial<ConstructorParameters<typeof ChunkRenderedImageSource>[0]>): number {
  const source = new ChunkRenderedImageSource({ ...base, ...options });
  try {
    return source.inspect().cacheLimitBytes;
  } finally {
    source.dispose();
  }
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("imageLayerCacheBytes", () => {
  it("scales with reported device memory", () => {
    expect(imageLayerCacheBytes(8)).toBe(IMAGE_LAYER_CACHE_BYTES);
    expect(imageLayerCacheBytes(4)).toBe(IMAGE_LAYER_CACHE_BYTES_MEDIUM);
    expect(imageLayerCacheBytes(2)).toBe(IMAGE_LAYER_CACHE_BYTES_LOW);
    expect(imageLayerCacheBytes(0.5)).toBe(IMAGE_LAYER_CACHE_BYTES_LOW);
  });

  it("keeps the original 64 MiB when the browser does not report memory", () => {
    expect(imageLayerCacheBytes(undefined)).toBe(IMAGE_LAYER_CACHE_BYTES_LOW);
    expect(imageLayerCacheBytes(Number.NaN)).toBe(IMAGE_LAYER_CACHE_BYTES_LOW);
    expect(IMAGE_LAYER_CACHE_BYTES_LOW).toBe(64 * 1024 * 1024);
  });
});

describe("ChunkRenderedImageSource cache budget", () => {
  it("gives the image layer the device-scaled budget by default", () => {
    vi.stubGlobal("navigator", { ...navigator, deviceMemory: 8 });
    expect(limitFor({})).toBe(IMAGE_LAYER_CACHE_BYTES);
    vi.stubGlobal("navigator", { ...navigator, deviceMemory: 2 });
    expect(limitFor({ layer: "image" })).toBe(IMAGE_LAYER_CACHE_BYTES_LOW);
  });

  it("keeps the ChunkDataSource default for the region layer", () => {
    vi.stubGlobal("navigator", { ...navigator, deviceMemory: 8 });
    expect(limitFor({ layer: "region" })).toBe(64 * 1024 * 1024);
  });

  it("honours an explicit budget", () => {
    expect(limitFor({ cacheBytes: 1024 })).toBe(1024);
  });
});
