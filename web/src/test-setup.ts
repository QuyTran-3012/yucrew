import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";
afterEach(cleanup);

// Giới hạn mặc định 1 giây quá ngắn khi máy đang tải nặng.
configure({ asyncUtilTimeout: 4000 });
