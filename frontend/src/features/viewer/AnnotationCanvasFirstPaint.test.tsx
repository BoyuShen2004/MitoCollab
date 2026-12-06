import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AnnotationCanvas from "./AnnotationCanvas";

/**
 * The first layer's labels must appear even when they finish loading before
 * the stage has a size on screen. The stage is sized by `layoutStage` once
 * the image and shell are measured; drawing the labels earlier has nothing
 * to draw into, so the layout change has to repaint them. (Without it the
 * labels of the opened layer stayed invisible until the annotator changed
 * layer.)
 */

const harness = vi.hoisted(() => ({ fetchObjectUrl: vi.fn() }));

vi.mock("../../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: 4 } }) }));
vi.mock("../rendering", () => ({
  phase14ChunkRendererEnabled: () => false,
  ChunkRenderedImageSource: class {},
}));
vi.mock("./Labels3DPanel", () => ({ default: () => <div /> }));
vi.mock("../../api/viewer", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/viewer")>()),
  fetchObjectUrl: harness.fetchObjectUrl,
  getTrackingPrompts: async () => ({ version: 1, items: [], pending_review: null }),
}));

const W = 8;
const H = 8;
const meta = {
  shape: { z: 2, y: H, x: W },
  dtype: "uint8",
  axes: ["z", "y", "x"],
  has_label: true,
  has_region_mask: false,
  volume_id: 3,
  ready_streaming: false,
  region_ready_streaming: false,
  display_range: { lo: 0, hi: 255 },
};
const api = {
  getVolumeMeta: vi.fn(async () => meta),
  getLabelState: vi.fn(async () => ({ max_label_id: 5, next_label_id: 6 })),
  getLabelsSummary: vi.fn(async () => ({
    labels: [{ id: 5, state: "edited", voxel_count: 8, origin: "manual", z_start: 0, z_end: 0 }],
    stats: { total: 1, proposed: 0, edited: 1, verified: 0 },
  })),
  getLabelIds: vi.fn(async () => ({
    shape: [H, W] as [number, number],
    runs: [[5, W], [0, H * W - W]] as [number, number][],
  })),
  imageSlicePath: (volumeId: number, p: { axis: string; index: number }) =>
    `/image/${volumeId}/${p.axis}/${p.index}`,
  regionMaskSlicePath: (volumeId: number, p: { axis: string; index: number }) =>
    `/region/${volumeId}/${p.axis}/${p.index}`,
  getRegionIndex: vi.fn(async () => ({ axis: "z", length: 0, indices: [] })),
  getRegionLabelIds: vi.fn(async () => ({ has_region: false, ids: [] })),
  fetchLabels3DMesh: vi.fn(),
};

/** On-screen size of the shell and stage; 0 until "layout" happens. */
let screenSize = 0;
const restore: (() => void)[] = [];

function stubGetter(proto: object, name: string, get: () => number) {
  const previous = Object.getOwnPropertyDescriptor(proto, name);
  Object.defineProperty(proto, name, { configurable: true, get });
  restore.push(() => {
    if (previous) Object.defineProperty(proto, name, previous);
    else delete (proto as Record<string, unknown>)[name];
  });
}

describe("first layer paint", () => {
  beforeEach(() => {
    screenSize = 0;
    harness.fetchObjectUrl.mockReset().mockImplementation(async (p: string) => `blob:${p}`);
    stubGetter(HTMLElement.prototype, "clientWidth", () => screenSize * 100);
    stubGetter(HTMLElement.prototype, "clientHeight", () => screenSize * 100);
    stubGetter(HTMLImageElement.prototype, "naturalWidth", () => W);
    stubGetter(HTMLImageElement.prototype, "naturalHeight", () => H);
    vi.spyOn(HTMLCanvasElement.prototype, "getBoundingClientRect").mockImplementation(() => {
      const s = screenSize * W;
      return { left: 0, top: 0, width: s, height: s, right: s, bottom: s, x: 0, y: 0, toJSON: () => ({}) } as DOMRect;
    });
    vi.stubGlobal("ResizeObserver", class {
      observe() {}
      disconnect() {}
    });
  });

  afterEach(() => {
    while (restore.length) restore.pop()!();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("draws labels that loaded before the stage had a size", async () => {
    render(<AnnotationCanvas taskId={5} volumeId={3} zStart={0} zEnd={1} editable api={api as never} />);
    await screen.findByRole("button", { name: "Fit window" });
    await waitFor(() => expect(api.getLabelIds).toHaveBeenCalled());
    await waitFor(() => expect(api.getLabelsSummary).toHaveBeenCalled());
    const overlay = document.querySelector(".canvas-stage canvas:not([aria-label])") as HTMLCanvasElement;
    // Labels are in, but nothing could be drawn yet (default canvas size).
    expect([overlay.width, overlay.height]).toEqual([300, 150]);

    // The image arrives and the shell/stage get their on-screen size.
    screenSize = 1;
    fireEvent.load(document.querySelector(".canvas-stage img")!);
    await waitFor(() => expect([overlay.width, overlay.height]).toEqual([W, H]));
  });
});
