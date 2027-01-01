import { defineConfig } from "@playwright/test";
const port = process.env.E2E_PORT ?? "3100";

// Trình duyệt mới nào cũng bị đưa sang hướng dẫn lần đầu; các bài ở đây bắt đầu như đã đi qua nó.
const firstRunDone = JSON.stringify({
  mode: "trial",
  recoveryConfirmed: true,
  skippedSteps: [],
  closed: true,
  revision: 1,
});
export default defineConfig({
  testDir: "./e2e",
  retries: 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: `http://127.0.0.1:${port}`,
    storageState: {
      cookies: [],
      origins: ["127.0.0.1", "localhost"].map((host) => ({
        origin: `http://${host}:${port}`,
        localStorage: [{ name: "aegisflow-fixture-first-run", value: firstRunDone }],
      })),
    },
    trace: "retain-on-failure",
    channel: process.env.CI ? undefined : "chrome",
    launchOptions: { args: ["--no-sandbox"] },
  },
  projects: [
    { name: "desktop-1440", use: { viewport: { width: 1440, height: 900 } } },
    { name: "desktop-1024", use: { viewport: { width: 1024, height: 768 } } },
  ],
  webServer: {
    command: `npm run start -- -p ${port}`,
    url: `http://127.0.0.1:${port}`,
    reuseExistingServer: false,
  },
});
