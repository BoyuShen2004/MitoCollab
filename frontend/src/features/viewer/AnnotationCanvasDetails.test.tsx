import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  authedViewerApi, publicHardCaseApi, publicScopedShareApi, publicTaskShareApi, submissionSnapshotApi,
} from "../../api/viewer";
import { labelMeasurement } from "../../test/labelMeasurement";
import AnnotationCanvas from "./AnnotationCanvas";

/** "Details" on the real canvas: where it is offered, that opening it leaves
 * the viewer alone, Escape, and rows going out of date after a save. */

vi.mock("../../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: 4 } }) }));
vi.mock("../rendering", () => ({
  phase14ChunkRendererEnabled: () => false,
  ChunkRenderedImageSource: class {},
}));
vi.mock("./Labels3DPanel", () => ({ default: () => <div /> }));

const hoisted = vi.hoisted(() => ({
  fetchObjectUrl: vi.fn(), putLabelIds: vi.fn(), getTrackingPrompts: vi.fn(),
}));
vi.mock("../../api/viewer", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/viewer")>()), ...hoisted,
}));

const summary = {
  labels: [{ id: 6, voxel_count: 64, z_start: 4, z_end: 6, state: "proposed" as const, origin: "unknown" as const, verified_at: "" }],
  stats: { total: 1, proposed: 1, edited: 0, verified: 0 },
};
const measure = vi.fn();
const api = {
  getVolumeMeta: vi.fn(async () => ({
    shape: { z: 8, y: 4, x: 4 }, dtype: "uint8", axes: ["z", "y", "x"], has_label: true, has_region_mask: false,
    volume_id: 3, ready_streaming: false, region_ready_streaming: false, display_range: { lo: 0, hi: 255 },
  })),
  getLabelState: vi.fn(async () => ({ max_label_id: 6, next_label_id: 7 })),
  getLabelsSummary: vi.fn(async () => summary),
  getLabelIds: vi.fn(async () => ({ shape: [4, 4], runs: [[6, 16]], revision: "r1" })),
  imageSlicePath: () => "/image", regionMaskSlicePath: () => "/region",
  getRegionIndex: vi.fn(async () => ({ axis: "z", length: 0, indices: [] })),
  getRegionLabelIds: vi.fn(async () => ({ has_region: false, ids: [] })),
  fetchLabels3DMesh: vi.fn(),
  getLabelMeasurement: measure as unknown,
};

let task = 100; // the list outlives a mount, so each test has its own task
async function mount(mode: "view" | "annotate", readApi: object = api, onCommentLabel?: (id: number) => void) {
  const view = render(
    <MemoryRouter>
      <AnnotationCanvas taskId={task} volumeId={3} zStart={0} zEnd={7} mode={mode} editable={mode === "annotate"}
        api={readApi as never} onCommentLabel={onCommentLabel} />
    </MemoryRouter>,
  );
  await screen.findByTitle(/64 voxels/);
  await waitFor(() => expect(api.getLabelIds).toHaveBeenCalled());
  await act(async () => {});
  return view;
}
const overlay = () => {
  const canvas = [...document.querySelectorAll("canvas")].find(
    (c) => !c.hasAttribute("aria-hidden") && !c.hasAttribute("aria-label")) as HTMLCanvasElement;
  canvas.getBoundingClientRect = () =>
    ({ left: 0, top: 0, width: 4, height: 4, right: 4, bottom: 4, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
  canvas.setPointerCapture = () => {};
  canvas.releasePointerCapture = () => {};
  return canvas;
};
const rightClickImage = () => fireEvent.contextMenu(overlay(), { clientX: 2, clientY: 2 });
const rightClickRow = () => fireEvent.contextMenu(document.querySelector(".labels-list li")!, { clientX: 2, clientY: 2 });
const rowMenu = () => screen.getByRole("menu", { name: "Label 6 actions" });
const panel = () => screen.queryByRole("region", { name: "Mitochondrion details" });
const press = (key: string) => act(() => { window.dispatchEvent(new KeyboardEvent("keydown", { key })); });
const erase = () => {
  fireEvent.click(document.querySelector('button[title^="Erase (circular)"]')!);
  const canvas = overlay();
  act(() => {
    for (const type of ["pointerdown", "pointerup"]) {
      const event = new MouseEvent(type, { clientX: 1.5, clientY: 1.5, button: 0, bubbles: true });
      Object.defineProperty(event, "pointerId", { value: 1 });
      canvas.dispatchEvent(event);
    }
  });
};

describe("Details in the viewer", () => {
  beforeEach(() => {
    task += 1;
    hoisted.fetchObjectUrl.mockReset().mockResolvedValue("blob:image");
    hoisted.getTrackingPrompts.mockReset().mockResolvedValue({ version: 1, items: [], pending_review: null });
    hoisted.putLabelIds.mockReset().mockResolvedValue(
      { max_label_id: 6, next_label_id: 7, revision: "r2", changed_label_ids: [6] });
    measure.mockReset().mockImplementation(async (_task: number, id: number) => labelMeasurement(id));
    api.getLabelIds.mockClear();
  });

  it.each(["This layer", "All"])("opens from the row menu under %s", async (scope) => {
    await mount("annotate");
    fireEvent.click(screen.getByRole("button", { name: scope }));
    rightClickRow();
    expect(within(rowMenu()).getAllByRole("button").map((b) => b.textContent)).toEqual(["Details", "Verify", "Unverify"]);
    fireEvent.click(within(rowMenu()).getByRole("button", { name: "Details" }));
    expect(await screen.findByText("0.09481 µm³", { selector: "dd" })).toBeTruthy();
    expect(measure).toHaveBeenCalledWith(task, 6, expect.any(AbortSignal));
  });

  it("opens from the image without changing label, tool, layer or zoom, or saving", async () => {
    await mount("annotate");
    const state = () => ({
      active: (screen.getByTitle("Active label id") as HTMLInputElement).value,
      layer: (document.querySelector('input[title^="Go to z layer"]') as HTMLInputElement).value,
      zoom: (screen.getByTitle(/^Zoom percent/) as HTMLInputElement).value,
      tools: [...document.querySelectorAll(".tool-active, [aria-pressed='true']")].map((e) => e.textContent),
    });
    const before = state();
    expect(before.active).not.toBe("6");
    rightClickImage();
    fireEvent.click(screen.getByRole("button", { name: "Details of label 6" }));
    await screen.findByText("0.09481 µm³", { selector: "dd" });
    expect(state()).toEqual(before);
    expect(hoisted.putLabelIds).not.toHaveBeenCalled();
  });

  it("offers only Details in View mode, from both menus", async () => {
    await mount("view");
    rightClickRow();
    expect(within(rowMenu()).getAllByRole("button").map((b) => b.textContent)).toEqual(["Details"]);
    press("Escape");
    expect(screen.queryByRole("menu")).toBeNull();
    rightClickImage();
    const menu = document.querySelector(".canvas-context-menu") as HTMLElement;
    expect(within(menu).getAllByRole("button").map((b) => b.textContent)).toEqual(["Details"]);
    fireEvent.click(within(menu).getByRole("button"));
    await waitFor(() => expect(measure).toHaveBeenCalledTimes(1));
    expect(panel()).toBeTruthy();
  });

  it("keeps the review comment beside Details", async () => {
    await mount("view", api, vi.fn());
    rightClickImage();
    const menu = document.querySelector(".canvas-context-menu") as HTMLElement;
    expect(within(menu).getAllByRole("button").map((b) => b.textContent)).toEqual(["Comment on label #6", "Details"]);
  });

  it.each(["view", "annotate"] as const)("measures the ticked labels in %s mode and leaves the viewer alone", async (mode) => {
    await mount(mode);
    const state = () => [(document.querySelector('input[title^="Go to z layer"]') as HTMLInputElement).value,
      (screen.getByTitle(/^Zoom percent/) as HTMLInputElement).value,
      document.querySelectorAll(".labels-row-active").length,
      [...document.querySelectorAll(".tool-active")].map((e) => e.textContent).join()];
    const before = state();
    fireEvent.click(screen.getByRole("checkbox", { name: "Select label 6" }));
    expect(state()).toEqual(before);
    fireEvent.click(screen.getByRole("button", { name: "Measure selected (1)" }));
    expect(await screen.findByText("Done. 1 of 1 measured.")).toBeTruthy();
    expect(within(panel()!).getByRole("button", { name: "Copy All Mito (1)" })).toBeTruthy();
    expect(state()).toEqual(before);
    expect(hoisted.putLabelIds).not.toHaveBeenCalled();
  });

  it("offers no selecting or Details button where measurements are not offered", async () => {
    await mount("view", { ...api, getLabelMeasurement: undefined });
    expect(screen.queryByRole("checkbox", { name: /^Select label/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /[Dd]etails|Measure|Select all shown/ })).toBeNull();
  });

  it("stops the run and clears the selection when the task changes", async () => {
    let signal: AbortSignal | undefined;
    measure.mockImplementation((_task: number, _id: number, s: AbortSignal) => { signal = s; return new Promise(() => {}); });
    const view = await mount("annotate");
    fireEvent.click(screen.getByRole("checkbox", { name: "Select label 6" }));
    fireEvent.click(screen.getByRole("button", { name: "Measure selected (1)" }));
    expect(screen.getByText("0 of 1")).toBeTruthy();
    task += 1;
    view.rerender(
      <MemoryRouter>
        <AnnotationCanvas taskId={task} volumeId={3} zStart={0} zEnd={7} mode="annotate" editable api={api as never} />
      </MemoryRouter>,
    );
    await waitFor(() => expect(signal?.aborted).toBe(true));
    expect(panel()).toBeNull();
    expect(await screen.findByRole("button", { name: "Measure selected (0)" })).toBeTruthy();
  });

  it("has no menu at all where measurements are not offered", async () => {
    await mount("view", { ...api, getLabelMeasurement: undefined });
    rightClickRow();
    rightClickImage();
    expect(document.querySelector(".canvas-context-menu")).toBeNull();
  });

  it("is offered to signed-in viewers only: not on shares or snapshots", () => {
    expect(authedViewerApi.getLabelMeasurement).toBeTypeOf("function");
    for (const readApi of [publicHardCaseApi("t"), publicTaskShareApi("t"), publicScopedShareApi("t", 3),
      submissionSnapshotApi(9)]) {
      expect(readApi.getLabelMeasurement).toBeUndefined();
    }
  });

  it("closes on Escape, but only after a menu in front of it", async () => {
    await mount("annotate");
    rightClickImage();
    fireEvent.click(screen.getByRole("button", { name: "Details of label 6" }));
    await waitFor(() => expect(panel()).toBeTruthy());
    rightClickRow();
    press("Escape");
    expect(screen.queryByRole("menu")).toBeNull();
    expect(panel()).toBeTruthy();
    rightClickImage();
    press("Escape");
    expect(document.querySelector(".canvas-context-menu")).toBeNull();
    expect(panel()).toBeTruthy();
    press("Escape");
    expect(panel()).toBeNull();
  });

  it("warns about unsaved edits, then marks the row out of date after the save", async () => {
    await mount("annotate");
    rightClickRow();
    fireEvent.click(within(rowMenu()).getByRole("button", { name: "Details" }));
    await screen.findByText("0.09481 µm³", { selector: "dd" });
    expect(screen.queryByText(/Numbers are from the last save/)).toBeNull();
    erase();
    expect(await screen.findByText(/Numbers are from the last save/)).toBeTruthy();
    expect(screen.queryByText(/^Out of date/)).toBeNull();

    fireEvent.click(document.querySelector('button[title^="Save"]') ?? screen.getByRole("button", { name: /^Save/ }));
    expect(await screen.findByText(/^Out of date: the saved labels/)).toBeTruthy();
    expect(screen.queryByText(/Numbers are from the last save/)).toBeNull();

    measure.mockResolvedValue(labelMeasurement(6, { volume_um3: 0.05 }, { revision: "r2" }));
    fireEvent.click(within(panel()!).getByRole("button", { name: "Refresh" }));
    expect(await screen.findByText("0.05 µm³", { selector: "dd" })).toBeTruthy();
    expect(screen.queryByText(/^Out of date/)).toBeNull();
  });

  it("keeps the list when the viewer remounts, for example from View to Annotate", async () => {
    const view = await mount("view");
    rightClickRow();
    fireEvent.click(within(rowMenu()).getByRole("button", { name: "Details" }));
    await screen.findByText("0.09481 µm³", { selector: "dd" });
    view.unmount();
    await mount("annotate");
    expect(panel()).toBeNull();
    measure.mockReturnValue(new Promise(() => {}));
    rightClickRow();
    fireEvent.click(within(rowMenu()).getByRole("button", { name: "Details" }));
    expect(screen.getByText("1 in this list")).toBeTruthy();
  });
});
