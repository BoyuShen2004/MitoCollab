import { defineConfig } from "@playwright/test";

// Real-browser geometry checks for the 2D / 3D / Labels layout
// (e2e/canvas-layout.spec.ts). jsdom has no layout engine, so the auto-fit,
// splitter and Swap behaviour can only be verified here.
const executablePath = process.env.PLAYWRIGHT_CHROMIUM || undefined;

export default defineConfig({
  testDir: "./e2e",
  testMatch: ["canvas-layout.spec.ts", "boundary-repair.spec.ts", "voxel-preview.spec.ts"],
  timeout: 60_000,
  workers: 1,
  outputDir: process.env.PLAYWRIGHT_OUTPUT_DIR || "/tmp/mito-layout-playwright-results",
  reporter: "line",
  use: {
    baseURL: "http://127.0.0.1:5181",
    headless: true,
    launchOptions: { executablePath, args: ["--no-sandbox"] },
    screenshot: "only-on-failure",
  },
  webServer: {
    command: "npm run dev -- --host 127.0.0.1 --port 5181 --strictPort",
    url: "http://127.0.0.1:5181",
    reuseExistingServer: false,
  },
});
