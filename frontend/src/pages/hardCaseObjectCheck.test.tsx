import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import HardCaseDetailPage from "./HardCaseDetailPage";

const harness = vi.hoisted(() => ({ hardCase: null as unknown }));

vi.mock("../hooks/useAsync", () => ({
  useAsync: () => ({ data: harness.hardCase, loading: false, error: null, reload: vi.fn() }),
}));

vi.mock("../features/viewer/AnnotationCanvas", () => ({
  default: () => <div data-testid="annotation-canvas" />,
}));

vi.mock("../components/HardCaseNotesModal", () => ({
  HardCaseDiscussion: () => <div data-testid="discussion" />,
}));

vi.mock("../api/hardCases", () => ({
  getHardCase: vi.fn(),
  setHardCaseRevoked: vi.fn(),
  setHardCaseStatus: vi.fn(),
}));

const baseCase = {
  id: 4,
  token: "t",
  task: 7,
  task_status: "in_progress",
  project: 2,
  project_title: "P",
  volume: 9,
  volume_name: "chunk-a",
  label_id: 5,
  category: "",
  note: "",
  view_z: null,
  view_y: null,
  view_x: null,
  view_axis: "z",
  z_start: 0,
  z_end: 8,
  status: "open",
  revoked: false,
  created_by: 1,
  created_by_username: "alice",
  created_at: "2026-11-30T15:00:00Z",
  resolved_by: null,
  resolved_by_username: "",
  resolved_at: null,
  url: "/share/hard-case/t",
  app_url: "/hard-cases/4",
  can_annotate: false,
  can_take_down: false,
  can_edit_note: false,
  can_comment: true,
  message_count: 0,
};

function renderCase(objectCheck: unknown) {
  harness.hardCase = { ...baseCase, object_check: objectCheck };
  render(
    <MemoryRouter initialEntries={["/hard-cases/4"]}>
      <Routes>
        <Route path="/hard-cases/:id" element={<HardCaseDetailPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("hard case object check", () => {
  beforeEach(() => {
    harness.hardCase = null;
  });

  it("says when the object no longer exists", () => {
    renderCase({
      status: "missing",
      message: "This object no longer exists in the working version.",
    });
    expect(
      screen.getByText("This object no longer exists in the working version."),
    ).toBeTruthy();
  });

  it("says when the object has changed", () => {
    renderCase({
      status: "changed",
      message: "This object has changed since the case was raised.",
    });
    expect(screen.getByText("This object has changed since the case was raised.")).toBeTruthy();
  });

  it("shows nothing when unchanged or never recorded", () => {
    renderCase({ status: "unchanged", message: "" });
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("tolerates a response without the check", () => {
    renderCase(undefined);
    expect(screen.getByTestId("annotation-canvas")).toBeTruthy();
    expect(screen.queryByRole("status")).toBeNull();
  });
});
