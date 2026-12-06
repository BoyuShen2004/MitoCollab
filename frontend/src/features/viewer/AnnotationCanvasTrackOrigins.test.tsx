import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AnnotationCanvas from "./AnnotationCanvas";

/**
 * Track's new ids are saved as Proposed (origin "tracking"): after Confirm,
 * Save sends `new_label_origins` (putLabelIds' 9th argument); after Reject the
 * id is gone and nothing is sent for it.
 */

const track = vi.hoisted(() => ({
  getTrackingPrompts: vi.fn(),
  replaceTrackingPrompts: vi.fn(),
  trackTaskBatch: vi.fn(),
  reviewTrackingPreview: vi.fn(),
  putTrackingPrompt: vi.fn(),
  putLabelIds: vi.fn(),
  fetchObjectUrl: vi.fn(),
}));

vi.mock("../../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: 4 } }) }));

vi.mock("../rendering", () => ({
  phase14ChunkRendererEnabled: () => false,
  ChunkRenderedImageSource: class {},
}));

vi.mock("./Labels3DPanel", () => ({ default: () => <div /> }));

vi.mock("../../api/viewer", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/viewer")>()),
  fetchObjectUrl: track.fetchObjectUrl,
  getTrackingPrompts: track.getTrackingPrompts,
  replaceTrackingPrompts: track.replaceTrackingPrompts,
  putTrackingPrompt: track.putTrackingPrompt,
  trackTaskBatch: track.trackTaskBatch,
  reviewTrackingPreview: track.reviewTrackingPreview,
  putLabelIds: track.putLabelIds,
}));

const meta = {
  shape: { z: 4, y: 4, x: 4 },
  dtype: "uint8",
  axes: ["z", "y", "x"],
  has_label: true,
  has_region_mask: false,
  volume_id: 3,
  ready_streaming: false,
  region_ready_streaming: false,
  display_range: { lo: 0, hi: 255 },
};

/** One 4x4 plane, all background — what the propagation paints over. */
const emptyPlane = { shape: [4, 4] as [number, number], runs: [[0, 16]] as [number, number][] };
/** The propagated result: instance 9 across the top row. */
const trackedRuns = [[9, 4], [0, 12]] as [number, number][];

const queuedPrompt = {
  parent_id: 9,
  subclasses: [{ index: 1, seeds: [{ z: 0, rle: [[0, 4]] as [number, number][], shape: [4, 4] as [number, number] }] }],
  // The queue always carries the annotator's explicit inclusive bounds; here
  // they are the single layer this 4-layer fixture propagates over.
  start_z: 0,
  end_z: 0,
  z_range: [0, 0] as [number, number],
  status: "ready" as const,
};

const api = {
  getVolumeMeta: vi.fn(async () => meta),
  getLabelState: vi.fn(async () => ({ max_label_id: 2, next_label_id: 3 })),
  getLabelsSummary: vi.fn(async () => ({
    labels: [],
    stats: { total: 0, proposed: 0, edited: 0, verified: 0 },
  })),
  getLabelIds: vi.fn(async () => emptyPlane),
  imageSlicePath: (volumeId: number, p: { axis: string; index: number }) =>
    `/image/${volumeId}/${p.axis}/${p.index}`,
  regionMaskSlicePath: (volumeId: number, p: { axis: string; index: number }) =>
    `/region/${volumeId}/${p.axis}/${p.index}`,
  getRegionIndex: vi.fn(async () => ({ axis: "z", length: 0, indices: [] })),
  // Volume-wide Region only membership; these fixtures exercise the
  // per-plane half, so the server half is deliberately "no ROI known".
  getRegionLabelIds: vi.fn(async () => ({ has_region: false, ids: [] })),
  fetchLabels3DMesh: vi.fn(),
};

function mount() {
  return render(
    <AnnotationCanvas
      taskId={5}
      volumeId={3}
      zStart={0}
      zEnd={3}
      editable
      api={api as never}
    />,
  );
}

const confirmButton = () => screen.getByRole("button", { name: "Confirm" }) as HTMLButtonElement;
const rejectButton = () => screen.getByRole("button", { name: "Reject" }) as HTMLButtonElement;
const propagateButton = () =>
  screen.getByRole("button", { name: "Propagate selected" }) as HTMLButtonElement;

/** Wait for the first plane *and* the queue fetch to land, then propagate.
 * Propagating before the canvas holds a plane makes the returned plan look
 * stale, which is a test-harness race, not the behaviour under test. */
async function propagateQueuedClass() {
  await screen.findByRole("button", { name: "Fit window" });
  await waitFor(() => expect(api.getLabelIds).toHaveBeenCalled());
  await screen.findByText("Class 9");
  await waitFor(() => expect(propagateButton().disabled).toBe(false));
  await userEvent.click(propagateButton());
  await waitFor(() => expect(confirmButton().disabled).toBe(false));
}

describe("Track result origin", () => {
  beforeEach(() => {
    for (const fn of Object.values(track)) fn.mockReset();
    api.getLabelIds.mockClear();
    track.fetchObjectUrl.mockImplementation(async (path: string) => `blob:${path}`);
    track.getTrackingPrompts.mockResolvedValue({ version: 1, items: [queuedPrompt], pending_review: null });
    track.trackTaskBatch.mockResolvedValue({
      results: [{ final_id: 9, branch_ids: [], group: null }],
      done: 1,
      total: 1,
      axis: "z",
      slices: [{ index: 0, shape: [4, 4], runs: trackedRuns }],
    });
    track.replaceTrackingPrompts.mockImplementation(async (_id: number, items: unknown[]) => ({ version: 1, items }));
    track.putLabelIds.mockResolvedValue({ max_label_id: 9, next_label_id: 10, revision: "r2" });
  });

  it("saves a confirmed Track result with origin tracking", async () => {
    mount();
    await propagateQueuedClass();
    await userEvent.click(confirmButton());
    await waitFor(() => expect(confirmButton().disabled).toBe(true));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(track.putLabelIds).toHaveBeenCalled());
    expect(track.putLabelIds.mock.calls.map((call) => call[8])).toEqual([{ 9: "tracking" }]);
  });

  it("sends no tracking origin after Reject", async () => {
    mount();
    await propagateQueuedClass();
    await userEvent.click(rejectButton());
    await waitFor(() => expect(track.replaceTrackingPrompts).toHaveBeenCalled());
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    // Reject restores the empty plane; whatever Save writes carries no origin.
    for (const call of track.putLabelIds.mock.calls) expect(call[8]).toBeUndefined();
  });

  it("sends no tracking origin for an existing class the annotator tracked", async () => {
    // Label 9 is drawn on this layer but unknown to the server (as an unsaved
    // hand-drawn label is). "Track selected class" keeps its id, so the
    // propagated label is the annotator's, not a tool-made one.
    api.getLabelIds.mockResolvedValue({ shape: [4, 4], runs: [[9, 2], [0, 14]] });
    track.getTrackingPrompts.mockResolvedValue({ version: 1, items: [], pending_review: null });
    track.putTrackingPrompt.mockImplementation(async (_id: number, prompt: unknown) => prompt);
    render(
      <AnnotationCanvas taskId={5} volumeId={3} zStart={0} zEnd={3} initialActiveId={9} editable api={api as never} />,
    );
    const trackExisting = await screen.findByRole("button", { name: "Track selected class 9" });
    await waitFor(() => expect((trackExisting as HTMLButtonElement).disabled).toBe(false));
    await userEvent.click(trackExisting);
    await waitFor(() => expect(track.putTrackingPrompt).toHaveBeenCalledTimes(1));
    await screen.findByText("Class 9");
    await waitFor(() => expect(propagateButton().disabled).toBe(false));
    await userEvent.click(propagateButton());
    await waitFor(() => expect(confirmButton().disabled).toBe(false));
    await userEvent.click(confirmButton());
    await waitFor(() => expect(confirmButton().disabled).toBe(true));
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(track.putLabelIds).toHaveBeenCalled());
    for (const call of track.putLabelIds.mock.calls) expect(call[8]).toBeUndefined();
  });
});

