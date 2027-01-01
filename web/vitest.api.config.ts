import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    environment: "node",
    include: ["src/**/*.api-test.ts"],
    fileParallelism: false,
    testTimeout: 20000,
    // Khởi động máy chủ kiểm thử mất vài giây khi máy rảnh, lâu hơn nhiều khi máy tải nặng.
    hookTimeout: 70_000,
  },
});
