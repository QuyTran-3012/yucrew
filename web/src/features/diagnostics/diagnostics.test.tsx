import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { Diagnostics } from "./diagnostics";

const answer = "line one\n  exact text\nlast line  ";
const createdAt = "2026-12-31T10:11:12Z";

function show(client: ReturnType<typeof createHarness>["client"]) {
  return render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Diagnostics />
      </StudioProvider>
    </LocaleProvider>,
  );
}

beforeEach(() => {
  localStorage.setItem("aegisflow.locale", "en");
  Object.defineProperty(navigator, "onLine", { configurable: true, value: true });
});
afterEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

it("shows the API text byte for byte, requests the page language, and saves that exact text", async () => {
  const { client } = createHarness();
  const diagnostics = vi.fn(async () => ({ text: answer, createdAt }));
  client.diagnostics = diagnostics;
  const createObjectURL = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:test");
  const revokeObjectURL = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  show(client);

  await screen.findByRole("button", { name: "Save as file" });
  const text = document.querySelector("pre");
  if (!text) throw new Error("diagnostic_text_missing");
  expect(text.tagName).toBe("PRE");
  expect(text.textContent).toBe(answer);
  expect(diagnostics).toHaveBeenCalledExactlyOnceWith("en");
  expect(screen.getByText(/Created/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Save as file" }));
  expect(createObjectURL).toHaveBeenCalledOnce();
  const blob = createObjectURL.mock.calls[0][0] as Blob;
  expect(await blob.text()).toBe(answer);
  expect(click).toHaveBeenCalledOnce();
  await new Promise((resolve) => window.setTimeout(resolve, 1010));
  expect(revokeObjectURL).toHaveBeenCalledOnce();
  expect(diagnostics.mock.calls).toHaveLength(1);
});

it("copies the exact text and reports a refused clipboard write", async () => {
  const { client } = createHarness();
  client.diagnostics = async () => ({ text: answer, createdAt });
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) },
  });
  show(client);
  fireEvent.click(await screen.findByRole("button", { name: "Copy" }));
  expect(navigator.clipboard.writeText).toHaveBeenCalledExactlyOnceWith(answer);
  expect(await screen.findByRole("alert")).toHaveTextContent("Clipboard access was refused");
});

it("requests Vietnamese text when the page language is Vietnamese", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  const { client } = createHarness();
  const diagnostics = vi.fn(async () => ({ text: answer, createdAt }));
  client.diagnostics = diagnostics;
  show(client);
  expect(await screen.findByRole("heading", { name: "Báo lỗi" })).toBeInTheDocument();
  await screen.findByRole("button", { name: "Lưu thành tệp" });
  expect(diagnostics).toHaveBeenCalledExactlyOnceWith("vi");
  expect(document.querySelector("pre")?.textContent).toBe(answer);
});

it("shows loading and allows retry after a failed request", async () => {
  const { client } = createHarness();
  let calls = 0;
  client.diagnostics = async () => {
    calls += 1;
    if (calls === 1) throw new Error("offline");
    return { text: answer, createdAt };
  };
  show(client);
  expect(screen.getByRole("status")).toHaveTextContent("Loading");
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  await screen.findByRole("button", { name: "Save as file" });
  expect(document.querySelector("pre")?.textContent).toBe(answer);
  expect(calls).toBe(2);
});

it("shows owner refusal and offline states without requesting diagnostics", async () => {
  const { client } = createHarness();
  const diagnostics = vi.fn(async () => {
    throw new Error("owner_only");
  });
  client.diagnostics = diagnostics;
  show(client);
  expect(await screen.findByText("Only the owner can see this page.")).toBeInTheDocument();
  expect(diagnostics).toHaveBeenCalledOnce();

  Object.defineProperty(navigator, "onLine", { configurable: true, value: false });
  const { client: offlineClient } = createHarness();
  const offlineRequest = vi.fn();
  offlineClient.diagnostics = async () => {
    await offlineRequest();
    return { text: answer, createdAt };
  };
  show(offlineClient);
  expect(await screen.findByRole("status")).toHaveTextContent("You are offline");
  await waitFor(() => expect(offlineRequest).not.toHaveBeenCalled());
});
