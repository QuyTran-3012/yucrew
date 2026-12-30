import { defineConfig } from "@playwright/test";

const port = process.env.E2E_CONSOLE_PORT ?? "18443";
const baseURL = `https://console.yucrew.localhost:${port}`;
export default defineConfig({
  testDir: "./e2e-api",
  workers: 1,
  retries: 0,
  reporter: [["list"], ["html", { outputFolder: "playwright-api-report", open: "never" }]],
  outputDir: "test-results-api",
  use: {
    baseURL,
    ignoreHTTPSErrors: true,
    channel: process.env.CI ? undefined : "chrome",
    trace: "retain-on-failure",
    launchOptions: {
      args: ["--no-sandbox", "--host-resolver-rules=MAP console.yucrew.localhost 127.0.0.1"],
    },
  },
  webServer: {
    // exec: không có shell ở giữa, nên SIGTERM tới thẳng script và nó kịp dọn.
    command: "exec ../scripts/e2e-stack.sh",
    url: `${baseURL}/login`,
    ignoreHTTPSErrors: true,
    timeout: 120000,
    // Mặc định Playwright gửi SIGKILL, script sẽ không kịp dừng container và tiến trình con.
    gracefulShutdown: { signal: "SIGTERM", timeout: 20000 },
  },
});
