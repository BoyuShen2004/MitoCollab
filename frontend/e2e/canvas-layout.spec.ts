import { expect, test, type Page } from "@playwright/test";
import { installScientificFixture } from "./fixtures/scientific-workbench";

/**
 * A tall slice (768 x 960, like the MitoEM2 crops) in a wide window used to
 * leave wide black bars beside the 2D view while 3D Labels stayed a ~150 px
 * strip. These checks measure the real layout in Chromium.
 */
const W = 768;
const H = 960;
const MIN_CENTER_W = 360;
const SWAPPED_RIGHT_MAX = 420;

const LABELS = Array.from({ length: 30 }, (_, index) => ({
  id: index + 1, voxel_count: 1000 + index, z_start: 0, z_end: 63,
  state: "proposed", origin: "manual", verified_at: "",
}));

async function openTallSlice(page: Page, prefs?: Record<string, unknown>, withLabels = false,
  beforeOpen?: () => Promise<void>) {
  await installScientificFixture(page);
  await page.addInitScript((stored) => {
    localStorage.setItem("mito_token", "isolated-visual-fixture");
    if (stored) localStorage.setItem("mds.canvasLayout.v1", JSON.stringify(stored));
    else localStorage.removeItem("mds.canvasLayout.v1");
  }, prefs ?? null);
  // Registered after the fixture, so these win for the plane geometry.
  await page.route(/\/api\/volumes\/\d+\/meta\//, (route) => route.fulfill({ json: {
    shape: { z: 64, y: H, x: W }, dtype: "uint8", axes: ["z", "y", "x"], has_label: true,
    has_region_mask: false, volume_id: 9, ready_streaming: false, display_range: { lo: 0, hi: 255 },
  } }));
  await page.route(/\/api\/volumes\/\d+\/slice\//, (route) => route.fulfill({
    contentType: "image/svg+xml",
    body: `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}"><rect width="${W}" height="${H}" fill="#888"/><circle cx="${W / 2}" cy="${H / 2}" r="${W / 3}" fill="#bbb"/></svg>`,
  }));
  await page.route(/\/api\/tasks\/\d+\/label-ids\//, (route) => {
    if (route.request().method() !== "GET") return route.fallback();
    return route.fulfill({ json: { shape: [H, W], runs: [[0, H * W]], revision: "1" } });
  });
  if (withLabels) {
    await page.route(/\/api\/tasks\/\d+\/labels-summary\//, (route) => route.fulfill({ json: {
      labels: LABELS, stats: { total: LABELS.length, proposed: LABELS.length, edited: 0, verified: 0 },
    } }));
  }
  await beforeOpen?.();
  await page.goto("/editor/tasks/42");
  await expect(page.locator(".canvas-main-row")).toBeVisible({ timeout: 20_000 });
  await expect.poll(() => page.locator(".canvas-stage img").evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(W);
}

type Geometry = {
  rowW: number;
  /** The 2D column (canvas panel) width. */
  panelW: number;
  shellW: number;
  shellH: number;
  /** Shell width not covered by the image at Fit (the black bars). */
  spare: number;
  dockLayout: string;
  view3d: { w: number; h: number; bottom: number };
  rowBottom: number;
  labelsBottom: number;
  /** Label rows fully visible inside the Labels list viewport. */
  visibleLabelRows: number;
  panel3dBottom: number;
  labelsW: number;
  swapped: boolean;
};

function geometry(page: Page): Promise<Geometry> {
  return page.evaluate(() => {
    const rect = (selector: string) => document.querySelector(selector)!.getBoundingClientRect();
    const row = document.querySelector(".canvas-main-row") as HTMLElement;
    const shell = rect(".canvas-viewport-shell");
    const img = document.querySelector(".canvas-stage img") as HTMLImageElement;
    const fitted = Math.min(shell.width, shell.height * (img.naturalWidth / img.naturalHeight));
    const view = rect(".labels-3d-view");
    return {
      rowW: row.clientWidth,
      panelW: rect(".canvas-panel").width,
      shellW: shell.width,
      shellH: shell.height,
      spare: shell.width - fitted,
      dockLayout: row.dataset.dockLayout ?? "",
      view3d: { w: view.width, h: view.height, bottom: view.bottom },
      rowBottom: row.getBoundingClientRect().bottom,
      labelsBottom: rect(".labels-panel-slot").bottom,
      visibleLabelRows: (() => {
        const slot = rect(".labels-panel-slot");
        const scroller = document.querySelector(".labels-list")?.parentElement?.getBoundingClientRect() ?? slot;
        const bottom = Math.min(slot.bottom, scroller.bottom);
        return [...document.querySelectorAll(".labels-list li[data-row], .labels-list li")]
          .map((li) => li.getBoundingClientRect())
          .filter((r) => r.height > 10 && r.top >= scroller.top - 1 && r.bottom <= bottom + 1).length;
      })(),
      panel3dBottom: rect(".labels-3d-panel").bottom,
      labelsW: rect(".labels-panel-slot").width,
      swapped: row.dataset.swapped === "true",
    };
  });
}

const settled = async (page: Page) => {
  // Auto-fit converges in one step; give the grid and observers a beat.
  await expect.poll(async () => (await geometry(page)).spare, { timeout: 10_000 }).toBeLessThan(60);
  return geometry(page);
};

test("Track open: 2D hugs the tall slice and 3D gets a large cell", async ({ page }, info) => {
  await page.setViewportSize({ width: 1600, height: 900 });
  await openTallSlice(page);
  const g = await settled(page);
  await page.screenshot({ path: info.outputPath("track-open.png") });
  expect(g.spare).toBeGreaterThanOrEqual(0);
  // Default layout used a 320 x ~150 px 3D strip.
  expect(g.view3d.w).toBeGreaterThan(500);
  expect(g.view3d.h).toBeGreaterThan(250);
  expect(g.view3d.bottom).toBeLessThanOrEqual(g.panel3dBottom + 1);
});

test("Track collapsed: 3D moves into its own full-height column and refits", async ({ page }, info) => {
  await page.setViewportSize({ width: 1600, height: 900 });
  await openTallSlice(page);
  await settled(page);
  // Click (no drag) on the left rail collapses Track; auto-fit must react.
  await page.locator(".side-rail-left").click();
  await expect.poll(async () => (await geometry(page)).dockLayout).toBe("side");
  const g = await settled(page);
  await page.screenshot({ path: info.outputPath("track-collapsed.png") });
  expect(g.view3d.h).toBeGreaterThan(g.shellH * 0.8);
  expect(g.view3d.w).toBeGreaterThan(500);
  expect(g.labelsW).toBeGreaterThan(300);
});

test("height-only window resize refits the 2D width", async ({ page }) => {
  await page.setViewportSize({ width: 1600, height: 900 });
  await openTallSlice(page);
  const tall = await settled(page);
  await page.setViewportSize({ width: 1600, height: 700 });
  const short = await settled(page);
  expect(short.shellW).toBeLessThan(tall.shellW - 50);
});

test("Swap gives 3D the center and caps the right column", async ({ page }, info) => {
  await page.setViewportSize({ width: 1600, height: 900 });
  await openTallSlice(page);
  await page.locator(".side-rail-left").click();
  await expect.poll(async () => (await geometry(page)).dockLayout).toBe("side");
  await page.locator(".canvas-panel").getByRole("button", { name: "Swap" }).click();
  await expect.poll(async () => (await geometry(page)).swapped).toBe(true);
  await page.screenshot({ path: info.outputPath("swapped.png") });
  const g = await geometry(page);
  expect(g.dockLayout).toBe("stacked");
  expect(g.view3d.w).toBeGreaterThan(700);
  expect(g.labelsW).toBeLessThanOrEqual(SWAPPED_RIGHT_MAX + 1);
});

test("a remembered wide right area never squeezes 2D out on a small window", async ({ page }, info) => {
  await page.setViewportSize({ width: 1000, height: 700 });
  await openTallSlice(page, { rightW: 800, rightManual: true });
  const g = await geometry(page);
  await page.screenshot({ path: info.outputPath("small-window.png") });
  // The 2D column keeps its minimum (the shell inside is a few px narrower:
  // the panel's own padding and border).
  expect(g.panelW).toBeGreaterThanOrEqual(MIN_CENTER_W - 2);
  expect(g.view3d.bottom).toBeLessThanOrEqual(g.panel3dBottom + 1);
});

test("the 3D | Labels splitter resizes without clipping 3D or emptying Labels", async ({ page }) => {
  await page.setViewportSize({ width: 1600, height: 900 });
  await openTallSlice(page, { rightW: 500, rightManual: true }, true);
  await expect(page.locator(".labels-list li").first()).toBeVisible();
  const splitter = page.getByRole("separator");
  const box = (await splitter.boundingBox())!;
  const before = await geometry(page);
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2, 0, { steps: 5 }); // as small as allowed
  await page.mouse.up();
  const small = await geometry(page);
  expect(small.view3d.h).toBeLessThan(before.view3d.h);
  expect(small.view3d.bottom).toBeLessThanOrEqual(small.panel3dBottom + 1);
  expect(small.visibleLabelRows).toBeGreaterThanOrEqual(3);
  const moved = (await splitter.boundingBox())!;
  await page.mouse.move(moved.x + moved.width / 2, moved.y + moved.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2, 2000, { steps: 5 }); // as large as allowed
  await page.mouse.up();
  const large = await geometry(page);
  expect(large.view3d.h).toBeGreaterThan(before.view3d.h);
  expect(large.view3d.bottom).toBeLessThanOrEqual(large.panel3dBottom + 1);
  // Even with 3D as large as allowed, several label rows stay usable.
  expect(large.visibleLabelRows).toBeGreaterThanOrEqual(2);
  expect(large.labelsBottom).toBeLessThanOrEqual(large.rowBottom + 1);
});

test("a short window keeps both stacked cells inside the row", async ({ page }) => {
  await page.setViewportSize({ width: 1400, height: 560 });
  await openTallSlice(page, { rightW: 450, rightManual: true }, true);
  const g = await geometry(page);
  expect(g.labelsBottom).toBeLessThanOrEqual(g.rowBottom + 1);
  expect(g.view3d.bottom).toBeLessThanOrEqual(g.panel3dBottom + 1);
  expect(g.view3d.h).toBeGreaterThan(60);
});

test("a narrow window with Track open still leaves 2D its minimum", async ({ page }) => {
  await page.setViewportSize({ width: 900, height: 800 });
  await openTallSlice(page, { rightW: 800, rightManual: true });
  const g = await geometry(page);
  expect(g.panelW).toBeGreaterThanOrEqual(MIN_CENTER_W - 2);
});

test("dragging the right rail under Swap moves at once and keeps the normal width", async ({ page }) => {
  await page.setViewportSize({ width: 1600, height: 900 });
  await openTallSlice(page, { rightW: 900, rightManual: true });
  await page.locator(".canvas-panel").getByRole("button", { name: "Swap" }).click();
  await expect.poll(async () => (await geometry(page)).swapped).toBe(true);
  const before = await geometry(page);
  const rail = (await page.locator(".side-rail-right").boundingBox())!;
  await page.mouse.move(rail.x + rail.width / 2, rail.y + rail.height / 2);
  await page.mouse.down();
  await page.mouse.move(rail.x + rail.width / 2 - 60, rail.y + rail.height / 2, { steps: 4 });
  await page.mouse.up();
  const after = await geometry(page);
  expect(after.labelsW).toBeGreaterThan(before.labelsW + 40);
  await page.locator(".labels-3d-panel").getByRole("button", { name: "Swap" }).click();
  await expect.poll(async () => (await geometry(page)).swapped).toBe(false);
  const prefs = await page.evaluate(() => JSON.parse(localStorage.getItem("mds.canvasLayout.v1")!));
  expect(prefs.rightW).toBe(900);
  expect((await geometry(page)).dockLayout).toBe("side");
});

/** A labels-3d-mesh v1 body: one cube per requested label, spread along x
 * (whole-volume voxel coordinates), so framing one label is observable. */
function cubeMeshBody(labelIds: number[]): Buffer {
  const cube = (id: number) => {
    const x0 = id * 40;
    const v: number[] = [];
    for (const z of [10, 30]) for (const y of [100, 140]) for (const x of [x0, x0 + 20]) v.push(z, y, x);
    const f = [0, 1, 3, 0, 3, 2, 4, 6, 7, 4, 7, 5, 0, 4, 5, 0, 5, 1, 2, 3, 7, 2, 7, 6, 0, 2, 6, 0, 6, 4, 1, 5, 7, 1, 7, 3];
    return { id, v, f };
  };
  const meshes = labelIds.map(cube);
  const xs = meshes.flatMap((m) => m.v.filter((_, i) => i % 3 === 2));
  const head = new DataView(new ArrayBuffer(52));
  head.setUint32(0, 1, true);
  head.setUint32(4, meshes.length, true);
  [10, 100, Math.min(...xs), 20, 40, Math.max(...xs) - Math.min(...xs), 1, 1, 1]
    .forEach((value, i) => head.setFloat32(16 + i * 4, value, true));
  const parts: Buffer[] = [Buffer.from(head.buffer)];
  for (const m of meshes) {
    const h = new DataView(new ArrayBuffer(12));
    h.setInt32(0, m.id, true);
    h.setUint32(4, m.v.length / 3, true);
    h.setUint32(8, m.f.length / 3, true);
    parts.push(Buffer.from(h.buffer), Buffer.from(new Float32Array(m.v).buffer), Buffer.from(new Uint32Array(m.f).buffer));
  }
  return Buffer.concat(parts);
}

test("3D on a label focuses it: detail mesh, Focus chip, Show all", async ({ page }, info) => {
  await page.setViewportSize({ width: 1600, height: 900 });
  const bodies: { labels: number[]; detail?: number[] }[] = [];
  await openTallSlice(page, { rightW: 900, rightManual: true }, true);
  // After the fixture's catch-all /api/ route: later routes take precedence.
  await page.route(/\/api\/tasks\/\d+\/labels-3d-mesh\//, (route) => {
    const body = route.request().postDataJSON() as { labels: number[]; detail?: number[] };
    bodies.push(body);
    return route.fulfill({ contentType: "application/octet-stream", body: cubeMeshBody(body.labels) });
  });
  const button3D = (id: number) => page.locator(".labels-list li").nth(id - 1).locator("button[aria-pressed]");

  await button3D(5).click();
  await expect(page.locator(".labels-3d-focus-chip")).toContainText("Focus #5");
  await expect.poll(() => bodies.at(-1)).toEqual({ labels: [5], detail: [5] });
  await expect(page.locator(".labels-3d-status")).toContainText("1 label(s)");

  await button3D(7).click();
  await expect(page.locator(".labels-3d-focus-chip")).toContainText("Focus #7");
  await expect.poll(() => bodies.at(-1)).toEqual({ labels: [5, 7], detail: [7] });
  await expect(page.locator(".labels-3d-status")).toContainText("2 label(s)");
  await expect(button3D(7)).toHaveAttribute("aria-pressed", "true");
  await page.screenshot({ path: info.outputPath("focus-7.png") });

  await page.locator(".labels-3d-focus-chip").getByRole("button", { name: "Show all" }).click();
  await expect(page.locator(".labels-3d-focus-chip")).toHaveCount(0);
  await expect.poll(() => bodies.at(-1)).toEqual({ labels: [5, 7] });
});

test("at the splitter maximum with Filters open, label rows stay reachable", async ({ page }) => {
  await page.setViewportSize({ width: 1600, height: 900 });
  await openTallSlice(page, { rightW: 500, rightManual: true, dockSplit: 0.8 }, true);
  await expect(page.locator(".labels-list li").first()).toBeAttached();
  await page.getByRole("button", { name: /Filters Options/ }).click();
  // Scroll the whole Labels panel (it scrolls when its controls do not fit).
  await page.locator(".labels-panel").evaluate((el) => { el.scrollTop = el.scrollHeight; });
  const visible = await page.evaluate(() => {
    const slot = document.querySelector(".labels-panel-slot")!.getBoundingClientRect();
    const list = document.querySelector(".labels-list-scroll")!.getBoundingClientRect();
    return [...document.querySelectorAll(".labels-list li")]
      .map((li) => li.getBoundingClientRect())
      .filter((r) => r.height > 10 && r.top >= Math.max(slot.top, list.top) - 1 && r.bottom <= Math.min(slot.bottom, list.bottom) + 1)
      .length;
  });
  expect(visible).toBeGreaterThanOrEqual(2);
});

test("Solo over a focus requests the Solo label in detail; narrow dock keeps Swap", async ({ page }) => {
  await page.setViewportSize({ width: 1200, height: 900 });
  const bodies: { labels: number[]; detail?: number[] }[] = [];
  await openTallSlice(page, { rightW: 180, rightManual: true }, true);
  await page.route(/\/api\/tasks\/\d+\/labels-3d-mesh\//, (route) => {
    const body = route.request().postDataJSON() as { labels: number[]; detail?: number[] };
    bodies.push(body);
    return route.fulfill({ contentType: "application/octet-stream", body: cubeMeshBody(body.labels) });
  });
  const rowItem = (id: number) => page.locator(".labels-list li").nth(id - 1);
  await rowItem(3).locator("button[aria-pressed]").click();
  await rowItem(4).locator("button[aria-pressed]").click();
  await expect.poll(() => bodies.at(-1)).toEqual({ labels: [3, 4], detail: [4] });
  // Narrowest dock: the focus row is visible and Swap is not clipped.
  await expect(page.locator(".labels-3d-focus-chip")).toBeVisible();
  const swap = await page.locator(".labels-3d-panel .labels-3d-header").getByRole("button", { name: "Swap" }).boundingBox();
  const panel = await page.locator(".labels-3d-panel").boundingBox();
  expect(swap!.x + swap!.width).toBeLessThanOrEqual(panel!.x + panel!.width + 1);
  // Solo label 3 while 4 is focused: 3 becomes the protected detail mesh.
  await rowItem(3).locator('button[title^="Solo"]').click();
  await expect.poll(() => bodies.at(-1)).toEqual({ labels: [3, 4], detail: [3] });
  await expect(page.locator(".labels-3d-focus-chip")).toHaveCount(0);
});

test("2D label picks frame the live mask, including equal-zoom and off-layer picks", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  const blocks = [
    { id: 1, x: 24, y: 28, z: 0 },
    { id: 2, x: W - 64, y: H - 68, z: 0 },
    { id: 3, x: 480, y: 160, z: 3 },
  ];
  const side = 32;
  await openTallSlice(page, undefined, true, async () => {
    await page.route(/\/api\/tasks\/\d+\/labels-summary\//, (route) => route.fulfill({ json: {
      labels: blocks.map(({ id, z }) => ({ ...LABELS[id - 1], z_start: z, z_end: z })),
      stats: { total: 3, proposed: 3, edited: 0, verified: 0 },
    } }));
    await page.route(/\/api\/tasks\/\d+\/label-ids\//, (route) => {
      const z = Number(new URL(route.request().url()).searchParams.get("index"));
      const runs: number[][] = [];
      let end = 0;
      for (const b of blocks.filter((b) => b.z === z)) {
        for (let y = b.y; y < b.y + side; y++) {
          const start = y * W + b.x;
          runs.push([0, start - end], [b.id, side]);
          end = start + side;
        }
      }
      runs.push([0, H * W - end]);
      return route.fulfill({ json: { shape: [H, W], runs, revision: "1" } });
    });
  });
  const zoom = page.getByTitle(/^Zoom percent/);
  for (const block of [...blocks, blocks[0]]) {
    await page.getByTitle(new RegExp("^" + LABELS[block.id - 1].voxel_count + " voxels")).click();
    await expect(page.getByTitle(/^Go to z layer/)).toHaveValue(String(block.z + 1));
    await expect.poll(async () => Number(await zoom.inputValue())).toBeGreaterThan(100);
    await expect.poll(() => page.evaluate(({ x, y, w, h, size }) => {
      const vp = document.querySelector<HTMLElement>(".canvas-viewport")!;
      const port = vp.getBoundingClientRect();
      const stage = document.querySelector(".canvas-stage")!.getBoundingClientRect();
      const dx = stage.left + (x + size / 2) * stage.width / w - (port.left + vp.clientLeft + vp.clientWidth / 2);
      const dy = stage.top + (y + size / 2) * stage.height / h - (port.top + vp.clientTop + vp.clientHeight / 2);
      return Math.max(Math.abs(dx), Math.abs(dy));
    }, { x: block.x, y: block.y, w: W, h: H, size: side })).toBeLessThan(2);
  }
  await page.getByRole("button", { name: "Fit window" }).click();
  await expect(zoom).toHaveValue("100");
});
