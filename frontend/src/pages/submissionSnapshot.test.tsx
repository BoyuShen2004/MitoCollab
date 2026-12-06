import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ReviewLabelCommentList from "../components/ReviewLabelCommentList";
import { submissionSnapshotApi } from "../api/viewer";
import type { ReviewLabelComment } from "../types/reviewLabelComment";
import { TaskViewerPage } from "./ViewerPage";

const harness = vi.hoisted(() => ({
  task: null as unknown,
  canvasProps: vi.fn(),
  get: vi.fn(),
  postArrayBuffer: vi.fn(),
  getSubmission: vi.fn(),
}));

vi.mock("../hooks/useAsync", () => ({
  useAsync: () => ({ data: harness.task, loading: false, error: null, reload: vi.fn() }),
}));

vi.mock("../auth/AuthContext", () => ({
  useAuth: () => ({ user: { id: 12, username: "alice" }, isManager: true }),
}));

vi.mock("../features/viewer/AnnotationCanvas", () => ({
  default: (props: unknown) => {
    harness.canvasProps(props);
    return <div data-testid="annotation-canvas" />;
  },
}));

vi.mock("../api/submissions", () => ({
  getSubmission: harness.getSubmission,
  reviewSubmission: vi.fn(),
  submitInappTask: vi.fn(),
}));

vi.mock("../api/reviewLabelComments", () => ({
  listReviewLabelComments: vi.fn().mockResolvedValue([]),
  deleteReviewLabelComment: vi.fn(),
  saveReviewLabelComment: vi.fn(),
}));

vi.mock("../api/client", async (importOriginal) => {
  const original = await importOriginal<typeof import("../api/client")>();
  return {
    ...original,
    api: {
      ...original.api,
      get: harness.get,
      postArrayBuffer: harness.postArrayBuffer,
    },
  };
});

const task = {
  id: 7,
  project: 2,
  volume: 9,
  volume_name: "chunk-a",
  dataset: "Serial EM",
  assigned_to: 12,
  z_start: 0,
  z_end: 8,
  status: "submitted",
  annotation_locked: false,
  can_submit: true,
  can_annotate: true,
  submission_count: 2,
};

function renderAt(url: string, editable = false) {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <Routes>
        <Route path="/viewer/tasks/:id" element={<TaskViewerPage />} />
        <Route path="/editor/tasks/:id" element={<TaskViewerPage editable />} />
      </Routes>
    </MemoryRouter>,
  );
  void editable;
}

type CanvasProps = {
  api: ReturnType<typeof submissionSnapshotApi>;
  editable: boolean;
  mode: string;
};

const lastCanvas = () => harness.canvasProps.mock.lastCall?.[0] as CanvasProps;

beforeEach(() => {
  harness.task = task;
  harness.canvasProps.mockReset();
  harness.get.mockReset().mockResolvedValue({ labels: [], stats: {} });
  harness.postArrayBuffer.mockReset();
  harness.getSubmission.mockReset().mockResolvedValue({
    id: 42,
    task: 7,
    round_number: 2,
    submitted_at: "2026-11-30T15:00:00Z",
  });
});

describe("submissionSnapshotApi", () => {
  it("adds the submission to every label read", async () => {
    const snapshot = submissionSnapshotApi(42);
    await snapshot.getLabelIds(7, "z", 3);
    await snapshot.getLabelState(7);
    await snapshot.getLabelsSummary(7);
    await snapshot.getRegionLabelIds(7);
    const urls = harness.get.mock.calls.map((call) => String(call[0]));
    expect(urls).toEqual([
      "/tasks/7/label-ids/?axis=z&index=3&submission=42",
      "/tasks/7/label-state/?submission=42",
      "/tasks/7/labels-summary/?submission=42",
      "/tasks/7/region-label-ids/?submission=42",
    ]);
  });
});

describe("submissionSnapshotApi meshes", () => {
  it("keeps the focus label's detail request on the snapshot mesh", async () => {
    // A minimal valid mesh body: version 1, no meshes, no neighbours.
    const empty = new ArrayBuffer(52);
    new DataView(empty).setUint32(0, 1, true);
    harness.postArrayBuffer.mockResolvedValue(empty);
    await submissionSnapshotApi(42).fetchLabels3DMesh(7, [5, 6], undefined, [5]);
    expect(harness.postArrayBuffer).toHaveBeenCalledWith(
      "/tasks/7/labels-3d-mesh/?submission=42",
      { labels: [5, 6], detail: [5] },
      undefined,
    );
  });
});

describe("snapshot review mode", () => {
  it("reads the snapshot, disables editing and explains what is shown", async () => {
    renderAt("/viewer/tasks/7?submission=42&z=3&y=1&x=2&axis=z");

    const props = lastCanvas();
    expect(props.editable).toBe(false);
    expect(props.mode).toBe("view");
    await props.api.getLabelIds(7, "z", 3);
    expect(harness.get).toHaveBeenCalledWith(
      "/tasks/7/label-ids/?axis=z&index=3&submission=42",
      undefined,
    );

    expect(
      await screen.findByText(/Viewing submission round 2 \(submitted .+\) – read-only/),
    ).toBeTruthy();
    const working = screen.getByRole("link", { name: "Open current working version" });
    const href = working.getAttribute("href") ?? "";
    expect(href.startsWith("/viewer/tasks/7?")).toBe(true);
    expect(href).not.toContain("submission=");
    expect(href).toContain("z=3");
  });

  it("stays read-only even on the Annotate route", () => {
    renderAt("/editor/tasks/7?submission=42");
    expect(lastCanvas().editable).toBe(false);
    expect(lastCanvas().mode).toBe("view");
    expect(screen.queryByRole("button", { name: /Submit/ })).toBeNull();
  });

  it("leaves the ordinary viewer on the working copy", () => {
    renderAt("/viewer/tasks/7");
    expect(screen.queryByText(/read-only/)).toBeNull();
    expect(lastCanvas().api).not.toHaveProperty("snapshotSubmissionId");
  });
});

const comment = (overrides: Partial<ReviewLabelComment> = {}): ReviewLabelComment => ({
  id: 3,
  submission: 42,
  task: 7,
  label_id: 5,
  body: "split this",
  view_z: 3,
  view_y: 1,
  view_x: 2,
  view_axis: "z",
  author: 1,
  author_username: "manager",
  project_title: "P",
  volume_name: "chunk-a",
  z_start: 0,
  z_end: 8,
  round_number: 2,
  submission_source: "inapp",
  submission_review_status: "revision_requested",
  created_at: "2026-11-30T15:00:00Z",
  updated_at: "2026-11-30T15:00:00Z",
  ...overrides,
});

describe("feedback links", () => {
  it("View opens the snapshot and Annotate opens the working version", () => {
    render(
      <MemoryRouter>
        <ReviewLabelCommentList comments={[comment()]} />
      </MemoryRouter>,
    );
    const view = screen.getByRole("button", { name: "View" }).closest("a");
    const annotate = screen.getByRole("button", { name: "Annotate" }).closest("a");
    const viewHref = view?.getAttribute("href") ?? "";
    const annotateHref = annotate?.getAttribute("href") ?? "";
    expect(viewHref).toMatch(/^\/viewer\/tasks\/7\?/);
    expect(viewHref).toContain("submission=42");
    expect(viewHref).toContain("label=5");
    expect(annotateHref).toMatch(/^\/editor\/tasks\/7\?/);
    expect(annotateHref).not.toMatch(/[?&]submission=/);
    expect(annotateHref).toContain("from_submission=42");
  });

  it("warns on Annotate when the object no longer matches the submitted one", async () => {
    harness.get.mockImplementation(async (url: string) => {
      if (url === "/tasks/7/labels-summary/?submission=42") {
        return { labels: [{ id: 5, voxel_count: 100 }], stats: {} };
      }
      if (url === "/tasks/7/labels-summary/") {
        return { labels: [{ id: 5, voxel_count: 40 }], stats: {} };
      }
      return { labels: [], stats: {} };
    });
    renderAt("/editor/tasks/7?feedback=3&from_submission=42&label=5", true);

    expect(
      await screen.findByText(/This object has changed since round 2\./),
    ).toBeTruthy();
    const compare = screen.getByRole("link", { name: "Compare with the submitted version." });
    expect(compare.getAttribute("href")).toContain("/viewer/tasks/7?");
    expect(compare.getAttribute("href")).toContain("submission=42");
    expect(lastCanvas().editable).toBe(true);
  });

  it("does not warn when the object is unchanged", async () => {
    harness.get.mockImplementation(async () => ({
      labels: [{ id: 5, voxel_count: 100 }],
      stats: {},
    }));
    renderAt("/editor/tasks/7?feedback=3&from_submission=42&label=5", true);
    await waitFor(() => expect(harness.get).toHaveBeenCalledTimes(2));
    expect(screen.queryByText(/has changed since round/)).toBeNull();
  });
});

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="location">{location.pathname}{location.search}</div>;
}

describe("switching between a round and the working version", () => {
  it("Annotate from a snapshot opens the working version and remembers the round", async () => {
    render(
      <MemoryRouter initialEntries={["/viewer/tasks/7?feedback=3&submission=42&label=5"]}>
        <Routes>
          <Route path="/viewer/tasks/:id" element={<TaskViewerPage />} />
          <Route path="/editor/tasks/:id" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Annotate" }));
    const url = (await screen.findByTestId("location")).textContent ?? "";
    expect(url).toContain("/editor/tasks/7?");
    expect(url).not.toMatch(/[?&]submission=/);
    expect(url).toContain("from_submission=42");
  });

  it("View only from the editor returns to that round's snapshot", async () => {
    render(
      <MemoryRouter initialEntries={["/editor/tasks/7?feedback=3&from_submission=42&label=5"]}>
        <Routes>
          <Route path="/editor/tasks/:id" element={<TaskViewerPage editable />} />
          <Route path="/viewer/tasks/:id" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByRole("button", { name: "View only" }));
    const url = (await screen.findByTestId("location")).textContent ?? "";
    expect(url).toContain("submission=42");
    expect(url).not.toContain("from_submission");
  });
});
