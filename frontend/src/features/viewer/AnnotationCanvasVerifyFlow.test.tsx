import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import AnnotationCanvas from "./AnnotationCanvas";

/**
 * "Verify, then click the next label" must stay responsive: a layer jump asked
 * for while Verify's save is running is queued (it used to be dropped), Verify
 * ignores repeated clicks while one is in flight, a just-verified row stays
 * listed under Hide Verified until the next selection, and a save that touches
 * no 3D-pinned label does not rebuild the 3D meshes.
 */

vi.mock("../../auth/AuthContext", () => ({ useAuth: () => ({ user: { id: 4 } }) }));

vi.mock("../rendering", () => ({
  phase14ChunkRendererEnabled: () => false,
  ChunkRenderedImageSource: class {},
}));

vi.mock("./Labels3DPanel", () => ({
  default: (props: { refreshKey: number; labelIds: number[]; inspectId?: number | null }) => {
    hoisted.labels3DRefreshKeys.push(props.refreshKey);
    return (
      <div
        data-testid="labels-3d"
        data-ids={props.labelIds.join(",")}
        data-inspect={props.inspectId == null ? "" : String(props.inspectId)}
      />
    );
  },
}));

const hoisted = vi.hoisted(() => ({
  labels3DRefreshKeys: [] as number[],
  fetchObjectUrl: vi.fn(),
  putLabelIds: vi.fn(),
  setLabelLifecycle: vi.fn(),
  createHardCase: vi.fn(),
  listHardCaseMessages: vi.fn(),
  updateHardCaseNote: vi.fn(),
  addHardCaseMessage: vi.fn(),
  getTrackingPrompts: vi.fn(),
  trackTaskBatch: vi.fn(),
}));

vi.mock("../../api/hardCases", () => ({
  createHardCase: hoisted.createHardCase,
  listHardCaseMessages: hoisted.listHardCaseMessages,
  updateHardCaseNote: hoisted.updateHardCaseNote,
  addHardCaseMessage: hoisted.addHardCaseMessage,
}));

vi.mock("../../api/viewer", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/viewer")>()),
  fetchObjectUrl: hoisted.fetchObjectUrl,
  putLabelIds: hoisted.putLabelIds,
  setLabelLifecycle: hoisted.setLabelLifecycle,
  getTrackingPrompts: hoisted.getTrackingPrompts,
  trackTaskBatch: hoisted.trackTaskBatch,
}));

const meta = {
  shape: { z: 8, y: 4, x: 4 },
  dtype: "uint8",
  axes: ["z", "y", "x"],
  has_label: true,
  has_region_mask: false,
  volume_id: 3,
  ready_streaming: false,
  region_ready_streaming: false,
  display_range: { lo: 0, hi: 255 },
};

/** Label 6 fills rows 0-1 of every layer and label 9 rows 2-3. The summary
 * is stateful so Verify really turns a row "verified". */
const plane = { shape: [4, 4] as [number, number], runs: [[6, 8], [9, 8]] as [number, number][] };
const labelStates = new Map<number, "proposed" | "edited" | "verified">();
const summaryRow = (id: number, zStart: number) => ({
  id,
  voxel_count: 64,
  z_start: zStart,
  z_end: 6,
  state: labelStates.get(id) ?? ("proposed" as const),
  origin: "unknown" as const,
  verified_at: "",
});

const api = {
  getVolumeMeta: vi.fn(async () => meta),
  getLabelState: vi.fn(async () => ({ max_label_id: 9, next_label_id: 10 })),
  getLabelsSummary: vi.fn(async () => {
    const labels = [summaryRow(6, 0), summaryRow(9, 2)];
    const count = (state: string) => labels.filter((row) => row.state === state).length;
    return {
      labels,
      stats: { total: 2, proposed: count("proposed"), edited: count("edited"), verified: count("verified") },
    };
  }),
  getLabelIds: vi.fn(async () => plane),
  imageSlicePath: (volumeId: number, p: { axis: string; index: number }) =>
    `/image/${volumeId}/${p.axis}/${p.index}`,
  regionMaskSlicePath: (volumeId: number, p: { axis: string; index: number }) =>
    `/region/${volumeId}/${p.axis}/${p.index}`,
  getRegionIndex: vi.fn(async () => ({ axis: "z", length: 0, indices: [] })),
  getRegionLabelIds: vi.fn(async () => ({ has_region: false, ids: [] })),
  fetchLabels3DMesh: vi.fn(),
};

function mount(
  mode: "view" | "annotate" = "annotate",
  editPermission = mode === "annotate",
  onCommentLabel?: (labelId: number) => void,
) {
  return render(
    <MemoryRouter>
      <AnnotationCanvas
        taskId={5}
        volumeId={3}
        zStart={0}
        zEnd={7}
        mode={mode}
        editable={editPermission}
        api={api as never}
        onCommentLabel={onCommentLabel}
      />
    </MemoryRouter>,
  );
}

const layerInput = () =>
  document.querySelector('input[title^="Go to z layer"]') as HTMLInputElement;

const overlay = () =>
  [...document.querySelectorAll("canvas")].find(
    (c) => !c.hasAttribute("aria-hidden") && !c.hasAttribute("aria-label"),
  ) as HTMLCanvasElement;

/** Erase one pixel of label 6 so there is a pending layer to save. */
async function eraseOnePixel() {
  await screen.findByRole("button", { name: "Fit window" });
  await waitFor(() => expect(api.getLabelIds).toHaveBeenCalled());
  fireEvent.change(screen.getByTitle("Active label id"), { target: { value: "6" } });
  fireEvent.click(document.querySelector('button[title^="Erase (circular)"]')!);
  const target = overlay();
  target.getBoundingClientRect = () =>
    ({ left: 0, top: 0, width: 4, height: 4, right: 4, bottom: 4, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
  target.setPointerCapture = () => {};
  target.releasePointerCapture = () => {};
  const pointer = (type: string) => {
    const event = new MouseEvent(type, { clientX: 1.5, clientY: 1.5, button: 0, bubbles: true });
    Object.defineProperty(event, "pointerId", { value: 1 });
    return event;
  };
  act(() => {
    target.dispatchEvent(pointer("pointerdown"));
    target.dispatchEvent(pointer("pointerup"));
  });
  await act(async () => {});
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => { resolve = r; });
  return { promise, resolve };
}

const lastRefreshKey = () =>
  hoisted.labels3DRefreshKeys[hoisted.labels3DRefreshKeys.length - 1];

const verifyButton = () => screen.getByRole("button", { name: /Verify(ing…)?$/ });

const listedIds = () =>
  [...document.querySelectorAll(".labels-list li")]
    .map((element) => Number(element.textContent?.trim().match(/^\d+/)?.[0]))
    .filter((id) => Number.isFinite(id));

/** The clickable id/swatch span of a Labels row (selects without jumping). */
const rowFor = (id: number) =>
  [...document.querySelectorAll(".labels-list li > span.row")].find(
    (element) => element.textContent?.trim().startsWith(String(id)),
  ) as HTMLElement;

/** The "z…" range of a Labels row (selects and jumps to z_start). */
const zRangeFor = (id: number) =>
  rowFor(id).querySelector(".labels-row-z") as HTMLElement;

const saved = (changed?: number[]) => ({
  max_label_id: 9,
  next_label_id: 10,
  ...(changed ? { changed_label_ids: changed } : {}),
});

async function pin(id: number) {
  await screen.findAllByTitle(/64 voxels/);
  const row = rowFor(id).closest("li") as HTMLElement;
  fireEvent.click(row.querySelector('button[title="Show in 3D view and focus it"]')!);
  await waitFor(() => expect(screen.getByTestId("labels-3d").dataset.ids).toBe(String(id)));
}

describe("Verify then select the next label", () => {
  beforeEach(() => {
    localStorage.clear();
    labelStates.clear();
    hoisted.labels3DRefreshKeys.length = 0;
    hoisted.fetchObjectUrl.mockReset().mockImplementation(async (path: string) => `blob:${path}`);
    hoisted.putLabelIds.mockReset().mockResolvedValue(saved([6]));
    hoisted.setLabelLifecycle.mockReset().mockImplementation(async (_task: number, id: number, action: string) => {
      if (action === "verify") labelStates.set(id, "verified");
      return { label_id: id, action, state: labelStates.get(id) ?? "edited", removed: false };
    });
    hoisted.getTrackingPrompts.mockReset().mockResolvedValue({
      version: 1,
      items: [],
      pending_review: null,
    });
    hoisted.trackTaskBatch.mockReset();
    hoisted.listHardCaseMessages.mockReset().mockResolvedValue([]);
    api.getLabelIds.mockClear();
    api.getLabelsSummary.mockClear();
  });

  it("queues a jump to the next label made while Verify is still saving", async () => {
    mount();
    await eraseOnePixel();
    const put = deferred<ReturnType<typeof saved>>();
    hoisted.putLabelIds.mockImplementationOnce(() => put.promise);
    fireEvent.click(screen.getByRole("button", { name: /Filters Options/ }));
    fireEvent.click(verifyButton());
    await waitFor(() => expect(hoisted.putLabelIds).toHaveBeenCalled());
    expect(layerInput().value).toBe("1");

    // Click label 9's z-range while the save is in flight: held, not dropped.
    fireEvent.click(zRangeFor(9));
    await act(async () => {});
    expect(layerInput().value).toBe("1");
    expect((screen.getByTitle("Active label id") as HTMLInputElement).value).toBe("9");

    await act(async () => put.resolve(saved([6])));
    await waitFor(() => expect(layerInput().value).toBe("3"));
    await waitFor(() => expect(hoisted.setLabelLifecycle).toHaveBeenCalledWith(5, 6, "verify"));
  });

  it("lets the newest queued jump win even when it targets the current layer", async () => {
    mount();
    await eraseOnePixel();
    const put = deferred<ReturnType<typeof saved>>();
    hoisted.putLabelIds.mockImplementationOnce(() => put.promise);
    fireEvent.click(screen.getByTitle("Save all edited layers to the working draft."));
    await waitFor(() => expect(hoisted.putLabelIds).toHaveBeenCalled());
    fireEvent.click(zRangeFor(9)); // layer 3
    fireEvent.click(zRangeFor(6)); // back to the open layer 1
    await act(async () => put.resolve(saved([6])));
    await act(async () => {});
    await act(async () => {});
    expect(layerInput().value).toBe("1");
  });

  it("ignores repeated Verify while one is in flight and shows progress", async () => {
    mount();
    await screen.findAllByTitle(/64 voxels/);
    const lifecycle = deferred<unknown>();
    hoisted.setLabelLifecycle.mockImplementationOnce(() => lifecycle.promise);
    fireEvent.click(screen.getByRole("button", { name: /Filters Options/ }));
    fireEvent.change(screen.getByTitle("Active label id"), { target: { value: "6" } });
    fireEvent.click(verifyButton());
    await waitFor(() => expect(hoisted.setLabelLifecycle).toHaveBeenCalledTimes(1));

    const busy = verifyButton();
    expect(busy.textContent).toBe("Verifying…");
    expect(busy).toHaveProperty("disabled", true);
    fireEvent.click(busy);
    fireEvent.keyDown(window, { key: "f", code: "KeyF" });
    await act(async () => {});
    expect(hoisted.setLabelLifecycle).toHaveBeenCalledTimes(1);

    await act(async () => lifecycle.resolve({ label_id: 6, action: "verify", state: "verified", removed: false }));
    await waitFor(() => expect(verifyButton().textContent).toBe("✓ Verify"));
    expect(verifyButton()).toHaveProperty("disabled", false);
  });

  it("keeps the just-verified row listed under Hide Verified until the next label is clicked", async () => {
    mount();
    await screen.findAllByTitle(/64 voxels/);
    fireEvent.click(screen.getByRole("checkbox", { name: /Hide Verified/i }));
    fireEvent.click(rowFor(6));
    fireEvent.click(screen.getByRole("button", { name: /Filters Options/ }));
    fireEvent.click(verifyButton());
    await waitFor(() => expect(hoisted.setLabelLifecycle).toHaveBeenCalledWith(5, 6, "verify"));
    await waitFor(() => expect(api.getLabelsSummary.mock.results.length).toBeGreaterThan(1));
    await act(async () => {});
    // Verified and refreshed, yet still listed where it was.
    expect(listedIds()).toEqual([6, 9]);

    fireEvent.click(rowFor(9));
    await waitFor(() => expect(listedIds()).toEqual([9]));
    expect((screen.getByTitle("Active label id") as HTMLInputElement).value).toBe("9");
  });

  it("does not rebuild 3D meshes when the save changed no pinned label", async () => {
    mount();
    await pin(9);
    await eraseOnePixel();
    const before = lastRefreshKey();
    fireEvent.click(screen.getByTitle("Save all edited layers to the working draft."));
    await waitFor(() => expect(hoisted.putLabelIds).toHaveBeenCalled());
    await act(async () => {});
    expect(lastRefreshKey()).toBe(before);
  });

  it("rebuilds 3D meshes when the server reports a pinned label changed", async () => {
    mount();
    await pin(6);
    await eraseOnePixel();
    const before = lastRefreshKey();
    fireEvent.click(screen.getByTitle("Save all edited layers to the working draft."));
    await waitFor(() => expect(lastRefreshKey()).toBe(before + 1));
  });

  it("rebuilds 3D meshes when an older server does not report changed ids", async () => {
    hoisted.putLabelIds.mockReset().mockResolvedValue(saved());
    mount();
    await pin(9);
    await eraseOnePixel();
    const before = lastRefreshKey();
    fireEvent.click(screen.getByTitle("Save all edited layers to the working draft."));
    await waitFor(() => expect(lastRefreshKey()).toBe(before + 1));
  });

  it("treats a 400 as an unknown outcome and rebuilds pinned meshes", async () => {
    // The server can answer 400 after it already flushed geometry (e.g. the
    // lifecycle sidecar write fails), so nothing may be assumed unchanged.
    hoisted.putLabelIds.mockReset().mockRejectedValue(new ApiError(400, "disk", { detail: "disk" }));
    mount();
    await pin(9);
    await eraseOnePixel();
    const before = lastRefreshKey();
    fireEvent.click(screen.getByTitle("Save all edited layers to the working draft."));
    await waitFor(() => expect(hoisted.putLabelIds).toHaveBeenCalled());
    await waitFor(() => expect(lastRefreshKey()).toBe(before + 1));
  });

  it("keeps the retained row's State-sort place across a repeated Verify", async () => {
    labelStates.set(9, "edited");
    mount();
    await screen.findAllByTitle(/64 voxels/);
    fireEvent.click(screen.getByRole("checkbox", { name: /Hide Verified/i }));
    fireEvent.click(screen.getByRole("button", { name: /Filters Options/ }));
    fireEvent.click(screen.getByRole("button", { name: "State" }));
    fireEvent.click(rowFor(6));
    expect(listedIds()).toEqual([6, 9]);

    fireEvent.click(verifyButton());
    await waitFor(() => expect(hoisted.setLabelLifecycle).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(verifyButton().textContent).toBe("✓ Verify"));
    fireEvent.click(verifyButton());
    await waitFor(() => expect(hoisted.setLabelLifecycle).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(verifyButton().textContent).toBe("✓ Verify"));
    await act(async () => {});
    // 6 was proposed before the first Verify: it stays ahead of edited 9.
    expect(listedIds()).toEqual([6, 9]);
  });

  it("still rebuilds pinned meshes changed by layers saved before a later layer failed", async () => {
    mount();
    await pin(6);
    await eraseOnePixel();
    fireEvent.keyDown(window, { key: "d", code: "KeyD" });
    await waitFor(() => expect(layerInput().value).toBe("2"));
    await waitFor(() => expect((api.getLabelIds.mock.calls as unknown[][]).some((call) => call[2] === 1)).toBe(true));
    await eraseOnePixel();
    hoisted.putLabelIds
      .mockReset()
      .mockResolvedValueOnce(saved([6]))
      .mockRejectedValueOnce(new ApiError(403, "not allowed", { detail: "not allowed" }));
    const before = lastRefreshKey();
    fireEvent.click(screen.getByTitle("Save all edited layers to the working draft."));
    await waitFor(() => expect(hoisted.putLabelIds).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(lastRefreshKey()).toBe(before + 1));
  });
});

describe("2D / 3D layout", () => {
  beforeEach(() => {
    localStorage.clear();
    hoisted.fetchObjectUrl.mockReset().mockImplementation(async (path: string) => `blob:${path}`);
    hoisted.getTrackingPrompts.mockReset().mockResolvedValue({ version: 1, items: [], pending_review: null });
    hoisted.listHardCaseMessages.mockReset().mockResolvedValue([]);
  });

  const mainRow = () => document.querySelector(".canvas-main-row") as HTMLElement;

  it("stacks 3D over Labels with a draggable, remembered splitter", async () => {
    mount();
    await screen.findByRole("button", { name: "Fit window" });
    expect(mainRow().dataset.dockLayout).toBe("stacked");
    expect(mainRow().style.gridTemplateAreas).toContain("dock-split");
    expect(mainRow().style.gridTemplateRows).toBe("minmax(min(200px, 40%), 50fr) 8px minmax(min(300px, 45%), 50fr)");

    mainRow().getBoundingClientRect = () =>
      ({ left: 0, top: 0, width: 1500, height: 1000, right: 1500, bottom: 1000, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
    const splitter = screen.getByRole("separator");
    splitter.setPointerCapture = () => {};
    splitter.releasePointerCapture = () => {};
    const pointer = (type: string, clientY: number) => {
      const event = new MouseEvent(type, { clientX: 10, clientY, button: 0, bubbles: true });
      Object.defineProperty(event, "pointerId", { value: 1 });
      return event;
    };
    act(() => {
      splitter.dispatchEvent(pointer("pointerdown", 500));
      splitter.dispatchEvent(pointer("pointermove", 700));
      splitter.dispatchEvent(pointer("pointerup", 700));
    });
    await waitFor(() =>
      expect(mainRow().style.gridTemplateRows).toBe("minmax(min(200px, 40%), 70fr) 8px minmax(min(300px, 45%), 30fr)"),
    );
    expect(JSON.parse(localStorage.getItem("mds.canvasLayout.v1")!).dockSplit).toBe(0.7);

    fireEvent.doubleClick(splitter);
    await waitFor(() =>
      expect(mainRow().style.gridTemplateRows).toBe("minmax(min(200px, 40%), 50fr) 8px minmax(min(300px, 45%), 50fr)"),
    );
  });

  it("persists handing the right width back to auto-fit (rail double-click)", async () => {
    localStorage.setItem("mds.canvasLayout.v1", JSON.stringify({ rightW: 500, rightManual: true }));
    mount();
    await screen.findByRole("button", { name: "Fit window" });
    const rail = document.querySelector(".side-rail-right") as HTMLElement;
    fireEvent.doubleClick(rail);
    await waitFor(() =>
      expect(JSON.parse(localStorage.getItem("mds.canvasLayout.v1")!).rightManual).toBe(false),
    );
  });

  it("caps the right column under Swap so 3D keeps the center", async () => {
    localStorage.setItem("mds.canvasLayout.v1", JSON.stringify({ rightW: 900, rightManual: true }));
    mount();
    await screen.findByRole("button", { name: "Fit window" });
    expect(mainRow().dataset.dockLayout).toBe("side");
    fireEvent.click(screen.getAllByRole("button", { name: "Swap" })[0]);
    await waitFor(() => expect(mainRow().dataset.swapped).toBe("true"));
    expect(mainRow().dataset.dockLayout).toBe("stacked");
    expect(mainRow().style.gridTemplateColumns.endsWith(" 420px")).toBe(true);
    // The remembered width is untouched and returns on unswap.
    expect(JSON.parse(localStorage.getItem("mds.canvasLayout.v1")!).rightW).toBe(900);
  });

  it("resizes 3D / Labels from the keyboard", async () => {
    mount();
    await screen.findByRole("button", { name: "Fit window" });
    const splitter = screen.getByRole("separator", { name: "Resize 3D Labels and Labels list" });
    expect(splitter.getAttribute("tabindex")).toBe("0");
    expect(splitter.getAttribute("aria-valuenow")).toBe("50");
    fireEvent.keyDown(splitter, { key: "ArrowDown" });
    await waitFor(() => expect(splitter.getAttribute("aria-valuenow")).toBe("55"));
    fireEvent.keyDown(splitter, { key: "End" });
    await waitFor(() => expect(splitter.getAttribute("aria-valuenow")).toBe("80"));
    expect(mainRow().style.gridTemplateRows).toContain("80fr");
    fireEvent.keyDown(splitter, { key: "Enter" });
    await waitFor(() => expect(splitter.getAttribute("aria-valuenow")).toBe("50"));
  });

  it("opens with a remembered wide right area as 3D beside Labels", async () => {
    localStorage.setItem("mds.canvasLayout.v1", JSON.stringify({ rightW: 800, rightManual: true }));
    mount();
    await screen.findByRole("button", { name: "Fit window" });
    expect(mainRow().dataset.dockLayout).toBe("side");
    expect(mainRow().style.gridTemplateAreas).toBe('"track left-rail main right-rail dock labels"');
    expect(screen.queryByRole("separator")).toBeNull();
  });
});

describe("3D focus from the Labels list", () => {
  beforeEach(() => {
    localStorage.clear();
    labelStates.clear();
    hoisted.labels3DRefreshKeys.length = 0;
    hoisted.fetchObjectUrl.mockReset().mockImplementation(async (path: string) => `blob:${path}`);
    hoisted.getTrackingPrompts.mockReset().mockResolvedValue({ version: 1, items: [], pending_review: null });
    hoisted.listHardCaseMessages.mockReset().mockResolvedValue([]);
  });

  const panel = () => screen.getByTestId("labels-3d");
  const button3D = (id: number) =>
    (rowFor(id).closest("li") as HTMLElement).querySelector("button[aria-pressed]") as HTMLButtonElement;

  it("follows row picks in 3D, replaces temporary pins, and preserves explicit pins", async () => {
    mount();
    await screen.findAllByTitle(/64 voxels/);
    fireEvent.click(rowFor(6));
    expect(panel().dataset.inspect).toBe("6");
    fireEvent.click(rowFor(6));
    expect(panel().dataset.ids).toBe("6");
    fireEvent.click(zRangeFor(9));
    expect(panel().dataset.inspect).toBe("9");
    expect(panel().dataset.ids).toBe("9");
    fireEvent.click(button3D(6));
    fireEvent.click(rowFor(6));
    fireEvent.click(rowFor(9));
    expect(panel().dataset.ids).toBe("6,9");
    fireEvent.click(screen.getByTitle("Remove every label from the 3D view"));
    expect(panel().dataset.ids).toBe("");
  });

  it("pins and focuses, refocuses a pinned label, and unpins the focused one", async () => {
    mount();
    await screen.findAllByTitle(/64 voxels/);

    fireEvent.click(button3D(6));
    await waitFor(() => expect(panel().dataset.inspect).toBe("6"));
    expect(panel().dataset.ids).toBe("6");
    expect(button3D(6).getAttribute("aria-pressed")).toBe("true");

    fireEvent.click(button3D(9));
    await waitFor(() => expect(panel().dataset.inspect).toBe("9"));
    expect(panel().dataset.ids).toBe("6,9");
    expect(button3D(6).getAttribute("aria-pressed")).toBe("false");

    // Already pinned, not focused: focus it, keep the pin set.
    fireEvent.click(button3D(6));
    await waitFor(() => expect(panel().dataset.inspect).toBe("6"));
    expect(panel().dataset.ids).toBe("6,9");

    // Focused: a second click removes it and ends the focus.
    fireEvent.click(button3D(6));
    await waitFor(() => expect(panel().dataset.ids).toBe("9"));
    expect(panel().dataset.inspect).toBe("");
  });

  it("keeps a Solo-pinned label pinned and focused after Solo ends once it is focused", async () => {
    mount();
    await screen.findAllByTitle(/64 voxels/);
    const soloButton = (id: number) =>
      (rowFor(id).closest("li") as HTMLElement).querySelector('button[title^="Solo"], button[title="Un-solo"]') as HTMLButtonElement;
    fireEvent.click(soloButton(6));
    await waitFor(() => expect(panel().dataset.ids).toBe("6"));
    fireEvent.click(button3D(6)); // pinned by Solo only -> focus it
    await waitFor(() => expect(panel().dataset.inspect).toBe("6"));
    fireEvent.click(soloButton(6)); // leave Solo
    await act(async () => {});
    expect(panel().dataset.ids).toBe("6");
    expect(panel().dataset.inspect).toBe("6");
  });

  it("ends the focus when Clear 3D removes every pin", async () => {
    mount();
    await screen.findAllByTitle(/64 voxels/);
    fireEvent.click(button3D(6));
    await waitFor(() => expect(panel().dataset.inspect).toBe("6"));
    fireEvent.click(screen.getByTitle("Remove every label from the 3D view"));
    await waitFor(() => expect(panel().dataset.ids).toBe(""));
    expect(panel().dataset.inspect).toBe("");
  });
});
