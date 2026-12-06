/**
 * Grid layout of the annotation surface: [Track | rail | 2D | rail | right].
 *
 * The right area holds the 3D Labels view ("dock") and the Labels list. It is
 * laid out one of two ways:
 *
 * - **stacked** (narrow right area, or Swap): 3D above Labels, with a
 *   draggable horizontal splitter ("dock-split") between them;
 * - **side** (right area at least {@link SIDE_BY_SIDE_MIN_W} wide): 3D gets its
 *   own full-height column and Labels keeps a fixed-width column beside it.
 *
 * {@link autoRightPanelWidth} sizes the right area so the 2D column is about
 * as wide as the fitted image: a tall slice in a wide window used to leave
 * large black bars on both sides of the 2D view while 3D stayed a 200 px strip.
 */

export const SIDE_PANEL_DEFAULT = 320;
export const SIDE_PANEL_MIN = 180;
/** Fixed width of the Labels column when 3D sits beside it. */
export const LABELS_COLUMN_W = 340;
/** Right-area width from which 3D moves into its own full-height column. */
export const SIDE_BY_SIDE_MIN_W = 700;
/** Right area may take at most this share of the main row. */
export const RIGHT_PANEL_MAX_SHARE = 0.72;
export const RIGHT_PANEL_MAX_FLOOR = 520;
export const DOCK_SPLIT_DEFAULT = 0.5;
export const DOCK_SPLIT_MIN = 0.2;
export const DOCK_SPLIT_MAX = 0.8;
export const DOCK_SPLIT_H = 8;
/** The 2D column never gets narrower than this because of the right area. */
export const MIN_CENTER_W = 360;
/** Under Swap the right area only holds the 2D preview and Labels. */
export const SWAPPED_RIGHT_MAX = 420;
/** Top cell (3D header + padding + the 140px viewport) and Labels minimums
 * (its title, filters, tabs, search and count rows plus ~3 list rows). On a
 * short row each falls back to a share of the height so the stack always
 * fits: 40% + 45% + splitter + gaps. */
export const DOCK_TOP_MIN_H = 200;
export const LABELS_MIN_H = 300;
export const DOCK_TOP_MIN_SHARE = 40;
export const LABELS_MIN_SHARE = 45;
/** Breathing room left around the fitted 2D image by the auto width. */
export const AUTO_FIT_MARGIN = 24;

export type DockLayout = "stacked" | "side";

export interface CanvasGridInput {
  /** Annotate mode has the Track column and left rail; View does not. */
  annotateMode: boolean;
  swapped: boolean;
  /** Track column width (0 when collapsed). */
  leftW: number;
  /** Right area width (0 when collapsed). */
  rightW: number;
  railW: number;
  /** Share of the right column's height given to the top (3D) cell. */
  dockSplit: number;
  /** Grid column gap in px (the CSS `gap`). */
  gapPx: number;
}

export interface CanvasGrid {
  columns: string;
  rows: string;
  areas: string;
  dockLayout: DockLayout;
}

/** Keyboard resizing of the 3D | Labels splitter: 5% per arrow press,
 * Home/End to the limits, Enter to the even split. `null` = not handled. */
export function dockSplitForKey(key: string, current: number): number | null {
  const split = clampDockSplit(current);
  switch (key) {
    case "ArrowUp":
      return clampDockSplit(Math.round((split - 0.05) * 100) / 100);
    case "ArrowDown":
      return clampDockSplit(Math.round((split + 0.05) * 100) / 100);
    case "Home":
      return DOCK_SPLIT_MIN;
    case "End":
      return DOCK_SPLIT_MAX;
    case "Enter":
      return DOCK_SPLIT_DEFAULT;
    default:
      return null;
  }
}

export function clampDockSplit(value: number): number {
  if (!Number.isFinite(value)) return DOCK_SPLIT_DEFAULT;
  return Math.min(DOCK_SPLIT_MAX, Math.max(DOCK_SPLIT_MIN, value));
}

/**
 * Width taken by everything in the main row except the 2D column and the
 * right area: the Track column and its rail (Annotate only), the right rail,
 * and the grid gaps between columns.
 */
export function reservedRowWidth(input: {
  annotateMode: boolean;
  leftW: number;
  railW: number;
  gapPx: number;
}): number {
  const { annotateMode, leftW, railW, gapPx } = input;
  return annotateMode ? leftW + railW + railW + gapPx * 4 : railW + gapPx * 2;
}

/** Largest right-area width for a main row `rowW` px wide, keeping at least
 * {@link MIN_CENTER_W} for 2D after the `reservedW` other columns. */
export function rightPanelMax(rowW: number, reservedW = 0): number {
  const share = Math.max(RIGHT_PANEL_MAX_FLOOR, rowW * RIGHT_PANEL_MAX_SHARE);
  const available = Math.max(0, rowW - reservedW - MIN_CENTER_W);
  // The right area's usual minimum gives way when the row cannot afford it,
  // so 2D always keeps MIN_CENTER_W (e.g. a narrow window with a wide Track).
  return Math.round(Math.min(share, available));
}

export function rightPanelMin(rowW: number, reservedW = 0): number {
  return Math.min(SIDE_PANEL_MIN, rightPanelMax(rowW, reservedW));
}

export function clampRightPanel(w: number, rowW: number, reservedW = 0): number {
  return Math.max(rightPanelMin(rowW, reservedW), Math.min(rightPanelMax(rowW, reservedW), Math.round(w)));
}

/**
 * The right area's rendered width. Swap has its own (narrow) width so the
 * 3D center is not starved, and dragging under Swap never overwrites the
 * normal-mode preference.
 */
export function effectiveRightWidth(input: {
  swapped: boolean;
  rightW: number;
  swappedRightW: number;
  rowW: number;
  reservedW: number;
}): number {
  const { swapped, rightW, swappedRightW, rowW, reservedW } = input;
  const wanted = swapped ? swappedRightW : rightW;
  return rowW > 0 ? clampRightPanel(wanted, rowW, reservedW) : wanted;
}

export function dockLayoutFor(rightW: number, swapped: boolean): DockLayout {
  return !swapped && rightW >= SIDE_BY_SIDE_MIN_W ? "side" : "stacked";
}

const quote = (cells: string[]) => `"${cells.join(" ")}"`;
/**
 * Integer fr factors (50/50, 80/20). Fractional factors summing below 1 are
 * a trap: once Labels hits its minimum it stops flexing, and a lone 0.8fr
 * track only receives 80% of the leftover space (CSS Grid "flex factor sum
 * < 1" rule), leaving a blank band under the stack.
 */
const splitFactors = (split: number): [number, number] => {
  const top = Math.round(split * 100);
  return [top, 100 - top];
};

export function canvasGridLayout(input: CanvasGridInput): CanvasGrid {
  const { annotateMode, swapped, leftW, rightW, railW, gapPx } = input;
  const lead = annotateMode ? [`${leftW}px`, `${railW}px`] : [];
  const leadAreas = annotateMode ? ["track", "left-rail"] : [];
  const dockLayout = dockLayoutFor(rightW, swapped);

  if (dockLayout === "side") {
    const labelsW = LABELS_COLUMN_W;
    const dockW = Math.max(0, rightW - labelsW - gapPx);
    return {
      columns: [...lead, "minmax(0, 1fr)", `${railW}px`, `${dockW}px`, `${labelsW}px`].join(" "),
      rows: "minmax(0, 1fr)",
      areas: quote([...leadAreas, "main", "right-rail", "dock", "labels"]),
      dockLayout,
    };
  }

  const [topFr, bottomFr] = splitFactors(clampDockSplit(input.dockSplit));
  // Swap moves 3D into the center and the 2D preview into the top-right cell.
  const center = swapped ? "dock" : "main";
  const top = swapped ? "main" : "dock";
  return {
    columns: [...lead, "minmax(0, 1fr)", `${railW}px`, `${rightW}px`].join(" "),
    rows:
      `minmax(min(${DOCK_TOP_MIN_H}px, ${DOCK_TOP_MIN_SHARE}%), ${topFr}fr) ${DOCK_SPLIT_H}px `
      + `minmax(min(${LABELS_MIN_H}px, ${LABELS_MIN_SHARE}%), ${bottomFr}fr)`,
    areas: [
      quote([...leadAreas, center, "right-rail", top]),
      quote([...leadAreas, center, "right-rail", "dock-split"]),
      quote([...leadAreas, center, "right-rail", "labels"]),
    ].join(" "),
    dockLayout,
  };
}

export interface AutoWidthInput {
  /** Current right-area width. */
  rightW: number;
  /** Current 2D shell (fit box) size. */
  shellW: number;
  shellH: number;
  /** Natural size of the displayed plane. */
  imageW: number;
  imageH: number;
  /** Width of the whole main row (for the max share). */
  rowW: number;
  /** Width of the other columns (see {@link reservedRowWidth}). */
  reservedW?: number;
}

/**
 * Right-area width that leaves the 2D column about as wide as the image at
 * Fit, or `null` when nothing should change. Never goes below the default
 * width (wide images keep the classic layout) or above the max share.
 */
export function autoRightPanelWidth(input: AutoWidthInput): number | null {
  const { rightW, shellW, shellH, imageW, imageH, rowW, reservedW = 0 } = input;
  if (!(shellW > 0 && shellH > 0 && imageW > 0 && imageH > 0 && rowW > 0)) return null;
  // The 2D width at which the image, fitted to the shell's height, just fits
  // (plus a margin). Solving for this — not "current spare width" — makes the
  // result converge in one step and also gives space back to 2D when a wider
  // plane (another axis) would otherwise be squeezed.
  const wantedShellW = imageW * (shellH / imageH) + AUTO_FIT_MARGIN;
  const max = rightPanelMax(rowW, reservedW);
  if (max <= 0) return null;
  // The default width is the floor unless the row is too small to afford it.
  const floor = Math.min(SIDE_PANEL_DEFAULT, max);
  const target = Math.max(floor, Math.min(max, Math.round(rightW + shellW - wantedShellW)));
  return Math.abs(target - rightW) >= AUTO_FIT_MARGIN ? target : null;
}

/** Per-browser layout preferences (a convenience; absent or blocked storage
 * simply means defaults). */
export interface LayoutPrefs {
  rightW?: number;
  /** The annotator dragged the right rail: stop auto-sizing it. */
  rightManual?: boolean;
  dockSplit?: number;
}

export const LAYOUT_PREFS_KEY = "mds.canvasLayout.v1";

export function readLayoutPrefs(): LayoutPrefs {
  try {
    const raw = globalThis.localStorage?.getItem(LAYOUT_PREFS_KEY);
    if (!raw) return {};
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return {};
    const prefs = parsed as Record<string, unknown>;
    return {
      rightW: typeof prefs.rightW === "number" && Number.isFinite(prefs.rightW) ? prefs.rightW : undefined,
      rightManual: prefs.rightManual === true,
      dockSplit: typeof prefs.dockSplit === "number" ? clampDockSplit(prefs.dockSplit) : undefined,
    };
  } catch {
    return {};
  }
}

export function writeLayoutPrefs(prefs: LayoutPrefs): void {
  try {
    globalThis.localStorage?.setItem(LAYOUT_PREFS_KEY, JSON.stringify(prefs));
  } catch {
    // Storage full or blocked: the layout still works, it just is not remembered.
  }
}
