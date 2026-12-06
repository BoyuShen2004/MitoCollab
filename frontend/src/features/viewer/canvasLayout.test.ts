import { describe, expect, it } from "vitest";
import {
  AUTO_FIT_MARGIN,
  canvasGridLayout,
  clampDockSplit,
  clampRightPanel,
  DOCK_SPLIT_MAX,
  DOCK_SPLIT_MIN,
  LABELS_COLUMN_W,
  rightPanelMax,
  SIDE_BY_SIDE_MIN_W,
  SIDE_PANEL_DEFAULT,
  SWAPPED_RIGHT_MAX,
  MIN_CENTER_W,
  autoRightPanelWidth,
  dockSplitForKey,
  effectiveRightWidth,
  reservedRowWidth,
} from "./canvasLayout";

const base = {
  annotateMode: true,
  swapped: false,
  leftW: 0,
  rightW: 320,
  railW: 14,
  dockSplit: 0.5,
  gapPx: 6,
};

describe("canvasGridLayout", () => {
  it("stacks 3D above Labels with a splitter when the right area is narrow", () => {
    const grid = canvasGridLayout(base);
    expect(grid.dockLayout).toBe("stacked");
    expect(grid.columns).toBe("0px 14px minmax(0, 1fr) 14px 320px");
    expect(grid.rows).toBe("minmax(min(200px, 40%), 50fr) 8px minmax(min(300px, 45%), 50fr)");
    expect(grid.areas).toBe(
      '"track left-rail main right-rail dock" '
        + '"track left-rail main right-rail dock-split" '
        + '"track left-rail main right-rail labels"',
    );
  });

  it("gives 3D its own full-height column when the right area is wide", () => {
    const grid = canvasGridLayout({ ...base, rightW: 900 });
    expect(grid.dockLayout).toBe("side");
    expect(grid.columns).toBe(`0px 14px minmax(0, 1fr) 14px ${900 - LABELS_COLUMN_W - 6}px ${LABELS_COLUMN_W}px`);
    expect(grid.rows).toBe("minmax(0, 1fr)");
    expect(grid.areas).toBe('"track left-rail main right-rail dock labels"');
  });

  it("switches exactly at the side-by-side threshold", () => {
    expect(canvasGridLayout({ ...base, rightW: SIDE_BY_SIDE_MIN_W - 1 }).dockLayout).toBe("stacked");
    expect(canvasGridLayout({ ...base, rightW: SIDE_BY_SIDE_MIN_W }).dockLayout).toBe("side");
  });

  it("keeps Swap stacked, with 3D in the center and the 2D preview on top", () => {
    const grid = canvasGridLayout({ ...base, rightW: 900, swapped: true });
    expect(grid.dockLayout).toBe("stacked");
    expect(grid.columns).toBe("0px 14px minmax(0, 1fr) 14px 900px");
    expect(grid.areas).toBe(
      '"track left-rail dock right-rail main" '
        + '"track left-rail dock right-rail dock-split" '
        + '"track left-rail dock right-rail labels"',
    );
  });

  it("drops the Track columns in View mode", () => {
    expect(canvasGridLayout({ ...base, annotateMode: false }).columns).toBe("minmax(0, 1fr) 14px 320px");
    expect(canvasGridLayout({ ...base, annotateMode: false, rightW: 800 }).areas).toBe(
      '"main right-rail dock labels"',
    );
  });

  it("clamps the split so neither cell can be dragged away", () => {
    expect(canvasGridLayout({ ...base, dockSplit: 0.99 }).rows).toBe(
      `minmax(min(200px, 40%), 80fr) 8px minmax(min(300px, 45%), 20fr)`,
    );
    expect(clampDockSplit(0)).toBe(DOCK_SPLIT_MIN);
    expect(clampDockSplit(1)).toBe(DOCK_SPLIT_MAX);
    expect(clampDockSplit(Number.NaN)).toBe(0.5);
  });
});

describe("right panel width", () => {
  it("allows a wide right area on a wide row", () => {
    expect(rightPanelMax(2000)).toBe(1440);
    expect(clampRightPanel(5000, 2000)).toBe(1440);
    expect(clampRightPanel(10, 2000)).toBe(180);
  });

  it("always leaves the 2D column its minimum after Track, rails and gaps", () => {
    const reserved = reservedRowWidth({ annotateMode: true, leftW: 320, railW: 14, gapPx: 7 });
    expect(reserved).toBe(320 + 14 + 14 + 28);
    // 1000px row with Track open: 1000 - 376 - 360 = 264.
    expect(rightPanelMax(1000, reserved)).toBe(1000 - reserved - MIN_CENTER_W);
    expect(clampRightPanel(800, 1000, reserved)).toBe(264);
    // A row too small for Track + right + 2D: the right area gives way so 2D
    // keeps its minimum (never a negative width).
    expect(rightPanelMax(500, reserved)).toBe(0);
    expect(clampRightPanel(800, 700, reservedRowWidth({ annotateMode: true, leftW: 520, railW: 14, gapPx: 7 }))).toBe(0);
    expect(rightPanelMax(1000 + 180, reserved)).toBe(1180 - reserved - MIN_CENTER_W);
  });

  it("reserves only the right rail and gaps in View mode", () => {
    expect(reservedRowWidth({ annotateMode: false, leftW: 320, railW: 14, gapPx: 7 })).toBe(28);
  });
});

describe("autoRightPanelWidth", () => {
  // The reported screen: a tall slice (~0.8 aspect) in a ~995 x 610 shell.
  const tall = { rightW: 320, shellW: 995, shellH: 610, imageW: 960, imageH: 1216, rowW: 1560 };

  it("hands the black bars beside a tall slice to the right area", () => {
    const fitted = 960 * (610 / 1216);
    const next = autoRightPanelWidth(tall)!;
    expect(next).toBe(Math.round(320 + 995 - (fitted + AUTO_FIT_MARGIN)));
    expect(next).toBeGreaterThanOrEqual(SIDE_BY_SIDE_MIN_W);
  });

  it("is stable once applied (the 2D column now fits the image)", () => {
    const next = autoRightPanelWidth(tall)!;
    const shellW = tall.shellW - (next - tall.rightW);
    expect(autoRightPanelWidth({ ...tall, rightW: next, shellW })).toBeNull();
  });

  it("gives space back to 2D for a wide plane, but never below the default", () => {
    expect(autoRightPanelWidth({ ...tall, imageW: 2000, imageH: 500 })).toBeNull();
    expect(autoRightPanelWidth({ ...tall, rightW: 600, imageW: 2000, imageH: 500 })).toBe(SIDE_PANEL_DEFAULT);
  });

  it("does not creep: a width-limited plane at the default width is left alone", () => {
    let rightW = SIDE_PANEL_DEFAULT;
    for (let step = 0; step < 5; step += 1) {
      const next = autoRightPanelWidth({ ...tall, rightW, imageW: 2000, imageH: 500 });
      if (next == null) break;
      rightW = next;
    }
    expect(rightW).toBe(SIDE_PANEL_DEFAULT);
  });

  it("respects the max share of the row", () => {
    expect(autoRightPanelWidth({ ...tall, imageW: 100, imageH: 2000 })).toBe(rightPanelMax(tall.rowW));
  });

  it("respects the space taken by an open Track column", () => {
    const reservedW = reservedRowWidth({ annotateMode: true, leftW: 320, railW: 14, gapPx: 7 });
    const next = autoRightPanelWidth({ ...tall, imageW: 100, imageH: 2000, reservedW })!;
    expect(next).toBe(rightPanelMax(tall.rowW, reservedW));
    expect(tall.rowW - reservedW - next).toBeGreaterThanOrEqual(MIN_CENTER_W);
  });

  it("does not force the default width onto a row too small for it", () => {
    const reservedW = reservedRowWidth({ annotateMode: true, leftW: 320, railW: 14, gapPx: 7 });
    const next = autoRightPanelWidth({ ...tall, rowW: 900, rightW: 600, imageW: 2000, imageH: 500, reservedW });
    expect(next).toBe(rightPanelMax(900, reservedW));
    expect(next!).toBeLessThan(SIDE_PANEL_DEFAULT);
  });

  it("does nothing without a measured shell or image", () => {
    expect(autoRightPanelWidth({ ...tall, shellW: 0 })).toBeNull();
    expect(autoRightPanelWidth({ ...tall, imageW: 0 })).toBeNull();
  });
});

describe("effectiveRightWidth", () => {
  const reservedW = reservedRowWidth({ annotateMode: true, leftW: 0, railW: 14, gapPx: 7 });

  it("uses the separate, narrow width under Swap so 3D keeps the center", () => {
    expect(effectiveRightWidth({ swapped: true, rightW: 900, swappedRightW: SWAPPED_RIGHT_MAX, rowW: 1600, reservedW }))
      .toBe(SWAPPED_RIGHT_MAX);
    expect(effectiveRightWidth({ swapped: false, rightW: 900, swappedRightW: SWAPPED_RIGHT_MAX, rowW: 1600, reservedW }))
      .toBe(900);
  });

  it("clamps the shown width to the row", () => {
    expect(effectiveRightWidth({ swapped: false, rightW: 1500, swappedRightW: 420, rowW: 1000, reservedW }))
      .toBe(rightPanelMax(1000, reservedW));
  });

  it("passes the stored width through before the row is measured", () => {
    expect(effectiveRightWidth({ swapped: false, rightW: 800, swappedRightW: 420, rowW: 0, reservedW })).toBe(800);
  });
});

describe("dockSplitForKey", () => {
  it("moves 5% per arrow and clamps at the limits", () => {
    expect(dockSplitForKey("ArrowDown", 0.5)).toBe(0.55);
    expect(dockSplitForKey("ArrowUp", 0.5)).toBe(0.45);
    expect(dockSplitForKey("ArrowDown", DOCK_SPLIT_MAX)).toBe(DOCK_SPLIT_MAX);
    expect(dockSplitForKey("ArrowUp", DOCK_SPLIT_MIN)).toBe(DOCK_SPLIT_MIN);
  });

  it("jumps with Home/End and resets with Enter", () => {
    expect(dockSplitForKey("Home", 0.5)).toBe(DOCK_SPLIT_MIN);
    expect(dockSplitForKey("End", 0.5)).toBe(DOCK_SPLIT_MAX);
    expect(dockSplitForKey("Enter", 0.7)).toBe(0.5);
  });

  it("ignores other keys", () => {
    expect(dockSplitForKey("a", 0.5)).toBeNull();
  });
});
