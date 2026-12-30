import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "tests/e2e", workers: 1, fullyParallel: false, timeout: 120_000, expect: { timeout: 15_000 }, reporter: [["list"]],
  use: { baseURL: process.env.TP_E2E_URL ?? "http://localhost:8080", viewport: { width: 1280, height: 850 }, acceptDownloads: true, trace: "retain-on-failure", launchOptions: process.env.TP_CHROMIUM ? { executablePath: process.env.TP_CHROMIUM } : {} },
});
