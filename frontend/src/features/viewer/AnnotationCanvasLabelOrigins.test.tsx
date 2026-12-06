import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AnnotationCanvas from "./AnnotationCanvas";

/**
 * Tool-created labels reach the server as Proposed: Save sends
 * `new_label_origins` (putLabelIds' 9th argument) for the brand-new ids a
 * tool put on each plane — and nothing for hand-drawn ids, undone results,
 * or ids the server already has.
 */

const harness = vi.hoisted(() => ({
  fetchObjectUrl: vi.fn(),
  putLabelIds: vi.fn(),
  putLabelBatch: vi.fn(),
  runSplitComponents: vi.fn(),
  runWatershed: vi.fn(),
  predictMaskFromBox: vi.fn(),
  binarySplitProps: vi.fn(),
}));

vi.mock("../../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: 4 } }) }));
vi.mock("../rendering", () => ({
  phase14ChunkRendererEnabled: () => false,
  ChunkRenderedImageSource: class {},
}));
vi.mock("./Labels3DPanel", () => ({ default: () => <div /> }));
// The 3D split dialog needs WebGL; the canvas only needs its Apply callback.
vi.mock("./BinarySplitReview", () => ({
  default: (props: unknown) => {
    harness.binarySplitProps(props);
    return <div />;
  },
}));
vi.mock("../../api/viewer", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/viewer")>()),
  fetchObjectUrl: harness.fetchObjectUrl,
  putLabelIds: harness.putLabelIds,
  putLabelBatch: harness.putLabelBatch,
  runSplitComponents: harness.runSplitComponents,
  runWatershed: harness.runWatershed,
  predictMaskFromBox: harness.predictMaskFromBox,
  getTrackingPrompts: async () => ({ version: 1, items: [], pending_review: null }),
}));

const W = 8;
const H = 8;
/** Stored label 5: one pixel at (row 1, col 6). */
const STORED_AT = 1 * W + 6;
const storedRuns = (): [number, number][] => [[0, STORED_AT], [5, 1], [0, H * W - STORED_AT - 1]];
/** A plan's result: 5 keeps its pixel, new id 9 fills row 4. */
const plannedRuns = (): [number, number][] => [
  [0, STORED_AT], [5, 1], [0, 4 * W - STORED_AT - 1], [9, W], [0, H * W - 5 * W],
];

const meta = {
  shape: { z: 4, y: H, x: W },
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
  getLabelsSummary: vi.fn(),
  getLabelIds: vi.fn(),
  imageSlicePath: () => "/image",
  regionMaskSlicePath: () => "/region",
  getRegionIndex: vi.fn(async () => ({ axis: "z", length: 0, indices: [] })),
  getRegionLabelIds: vi.fn(async () => ({ has_region: false, ids: [] })),
  fetchLabels3DMesh: vi.fn(),
};

const summaryWith5 = {
  labels: [{ id: 5, voxel_count: 1, z_start: 0, z_end: 0, state: "edited", origin: "manual", verified_at: "", can_revert: false }],
  stats: { total: 1, proposed: 0, edited: 1, verified: 0 },
};

const overlay = () =>
  [...document.querySelectorAll("canvas")].find(
    (c) => !c.hasAttribute("aria-hidden") && !c.hasAttribute("aria-label"),
  ) as HTMLCanvasElement;

function pointer(type: string, row: number, col: number) {
  const event = new MouseEvent(type, { clientX: col + 0.5, clientY: row + 0.5, button: 0, bubbles: true });
  Object.defineProperty(event, "pointerId", { value: 1 });
  return event;
}

function prepareOverlay() {
  const target = overlay();
  target.getBoundingClientRect = () =>
    ({ left: 0, top: 0, width: W, height: H, right: W, bottom: H, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
  target.setPointerCapture = () => {};
  target.releasePointerCapture = () => {};
  return target;
}

function clickPixel(row: number, col: number) {
  const target = prepareOverlay();
  act(() => {
    target.dispatchEvent(pointer("pointerdown", row, col));
    target.dispatchEvent(pointer("pointerup", row, col));
  });
}

function dragBox(r0: number, c0: number, r1: number, c1: number) {
  const target = prepareOverlay();
  act(() => {
    target.dispatchEvent(pointer("pointerdown", r0, c0));
    target.dispatchEvent(pointer("pointermove", r1, c1));
    target.dispatchEvent(pointer("pointerup", r1, c1));
  });
}

function toolButton(text: string) {
  const button = [...document.querySelectorAll("button")].find((b) => b.textContent === text);
  if (!button) throw new Error(`no ${text} button`);
  return button as HTMLButtonElement;
}

function mount() {
  return render(
    <AnnotationCanvas taskId={5} volumeId={3} zStart={0} zEnd={3} editable api={api as never} />,
  );
}

async function ready() {
  await screen.findByRole("button", { name: "Fit window" });
  await waitFor(() => expect(api.getLabelIds).toHaveBeenCalled());
  await waitFor(() => expect(api.getLabelsSummary).toHaveBeenCalled());
}

async function save() {
  await act(async () => screen.getByRole("button", { name: "Save" }).click());
  await waitFor(() => expect(harness.putLabelIds).toHaveBeenCalled());
}

/** `new_label_origins` of every putLabelIds call. */
const sentOrigins = () => harness.putLabelIds.mock.calls.map((call) => call[8]);

function setActive(id: number) {
  fireEvent.change(screen.getByTitle("Active label id"), { target: { value: String(id) } });
}

async function runSplitOn5() {
  setActive(5);
  fireEvent.click(screen.getByRole("button", { name: "Split" }));
  const buttons = await screen.findAllByRole("button", { name: "Split" });
  fireEvent.click(buttons[buttons.length - 1]);
  await waitFor(() => expect(harness.runSplitComponents).toHaveBeenCalled());
  await waitFor(() => expect(screen.getByRole("button", { name: "Save" })).toBeTruthy());
}

function clickCanvasUndo(label = "Undo") {
  const button = [...document.querySelectorAll(".tool-strip button")].find(
    (candidate) => candidate.textContent === label,
  );
  if (!button) throw new Error(`canvas ${label} button missing`);
  fireEvent.click(button);
}

describe("tool-created labels are saved with their origin", () => {
  const baseGetContext = HTMLCanvasElement.prototype.getContext;

  beforeEach(() => {
    window.localStorage.clear();
    harness.fetchObjectUrl.mockReset().mockImplementation(async (p: string) => `blob:${p}`);
    harness.putLabelIds.mockReset().mockResolvedValue({ max_label_id: 9, next_label_id: 10 });
    harness.putLabelBatch.mockReset().mockResolvedValue({ max_label_id: 9, next_label_id: 10, revision: "r2" });
    const plan = {
      target_label: 5,
      new_label_ids: [9],
      bbox: [0, 1, 0, H, 0, W],
      axis: "z",
      slices: [{ index: 0, shape: [H, W], before_runs: storedRuns(), runs: plannedRuns() }],
    };
    harness.runSplitComponents.mockReset().mockResolvedValue({ ...plan, components_kept: 2, voxels_cleared: 0 });
    harness.runWatershed.mockReset().mockResolvedValue(plan);
    harness.predictMaskFromBox.mockReset().mockResolvedValue({
      shape: [H, W],
      // A 2x2 mask at rows 2-3, cols 2-3.
      runs: [[0, 2 * W + 2], [1, 2], [0, W - 2], [1, 2], [0, H * W - 3 * W - 4]],
    });
    api.getLabelsSummary.mockReset().mockResolvedValue(summaryWith5);
    api.getLabelIds.mockReset().mockResolvedValue({
      shape: [H, W] as [number, number],
      runs: storedRuns(),
      revision: undefined,
    });
    vi.spyOn(HTMLCanvasElement.prototype, "getBoundingClientRect").mockReturnValue(
      { left: 0, top: 0, width: W, height: H, right: W, bottom: H, x: 0, y: 0, toJSON: () => ({}) } as DOMRect,
    );
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(function (
      this: HTMLCanvasElement,
      ...args: Parameters<HTMLCanvasElement["getContext"]>
    ) {
      return baseGetContext.apply(this, args as never) as never;
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
  });

  it("sends split for the new ids of a Split", async () => {
    mount();
    await ready();
    await runSplitOn5();
    await save();
    expect(sentOrigins()).toEqual([{ 9: "split" }]);
  });

  it("sends nothing for a Split that was undone, and split again after redo", async () => {
    mount();
    await ready();
    await runSplitOn5();
    clickCanvasUndo("Undo");
    clickCanvasUndo("Redo");
    await save();
    expect(sentOrigins()).toEqual([{ 9: "split" }]);
  });

  it("does not send an undone Split's id when the plane is saved for other edits", async () => {
    mount();
    await ready();
    await runSplitOn5();
    clickCanvasUndo("Undo");
    // A hand-drawn stroke keeps the plane pending; it reuses id 9.
    fireEvent.click(document.querySelector('button[title^="Paint the active instance"]') as HTMLButtonElement);
    setActive(9);
    clickPixel(6, 1);
    await save();
    expect(sentOrigins()).toEqual([undefined]);
  });

  it("sends watershed for the new ids of a seeded watershed", async () => {
    mount();
    await ready();
    fireEvent.click(toolButton("Seeds"));
    clickPixel(1, 6);
    clickPixel(1, 6);
    await waitFor(() => expect(toolButton("Run Watershed").disabled).toBe(false));
    fireEvent.click(toolButton("Run Watershed"));
    await waitFor(() => expect(harness.runWatershed).toHaveBeenCalled());
    await save();
    expect(sentOrigins()).toEqual([{ 9: "watershed" }]);
  });

  it("sends ai for a new id painted by an accepted SAM box mask", async () => {
    mount();
    await ready();
    setActive(7);
    fireEvent.click(toolButton("Box Mask"));
    dragBox(2, 2, 4, 4);
    await waitFor(() => expect(harness.predictMaskFromBox).toHaveBeenCalled());
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    fireEvent.keyDown(window, { key: "Enter" });
    await save();
    expect(sentOrigins()).toEqual([{ 7: "ai" }]);
  });

  it("sends no origin when SAM extends a label the server already has", async () => {
    mount();
    await ready();
    setActive(5);
    fireEvent.click(toolButton("Box Mask"));
    dragBox(2, 2, 4, 4);
    await waitFor(() => expect(harness.predictMaskFromBox).toHaveBeenCalled());
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    fireEvent.keyDown(window, { key: "Enter" });
    await save();
    expect(sentOrigins()).toEqual([undefined]);
  });

  it("sends no origin for a hand-drawn new label", async () => {
    mount();
    await ready();
    setActive(7);
    fireEvent.click(document.querySelector('button[title^="Paint the active instance"]') as HTMLButtonElement);
    clickPixel(6, 1);
    await save();
    expect(sentOrigins()).toEqual([undefined]);
  });

  it("sends each plane's origins when a multi-plane result is saved as one batch", async () => {
    // With a working revision, several pending planes go out in one batch PUT.
    api.getLabelIds.mockResolvedValue({
      shape: [H, W] as [number, number],
      runs: storedRuns(),
      revision: "r1",
    });
    harness.runSplitComponents.mockResolvedValue({
      target_label: 5,
      new_label_ids: [9],
      bbox: [0, 2, 0, H, 0, W],
      axis: "z",
      components_kept: 2,
      voxels_cleared: 0,
      slices: [0, 1].map((index) => ({
        index, shape: [H, W], before_runs: storedRuns(), runs: plannedRuns(),
      })),
    });
    mount();
    await ready();
    await runSplitOn5();
    await act(async () => screen.getByRole("button", { name: "Save" }).click());
    await waitFor(() => expect(harness.putLabelBatch).toHaveBeenCalledTimes(1));
    expect(harness.putLabelIds).not.toHaveBeenCalled();
    const planes = harness.putLabelBatch.mock.calls[0][3] as { index: number; new_label_origins?: unknown }[];
    expect(planes.map((plane) => [plane.index, plane.new_label_origins])).toEqual([
      [0, { 9: "split" }],
      [1, { 9: "split" }],
    ]);
  });

  it("sends split for the new id of an applied two-way split", async () => {
    mount();
    await ready();
    setActive(5);
    fireEvent.click(screen.getByRole("button", { name: "Split" }));
    fireEvent.click(await screen.findByRole("button", { name: "Preview 2-way split" }));
    await waitFor(() => expect(harness.binarySplitProps).toHaveBeenCalled());
    const props = harness.binarySplitProps.mock.lastCall![0] as {
      onApply: (axis: "z", slices: unknown[], newLabelIds: number[]) => Promise<boolean>;
    };
    let applied = false;
    await act(async () => {
      applied = await props.onApply(
        "z",
        [{ index: 0, shape: [H, W], before_runs: storedRuns(), runs: plannedRuns() }],
        [9],
      );
    });
    expect(applied).toBe(true);
    await save();
    expect(sentOrigins()).toEqual([{ 9: "split" }]);
  });
});
