import { render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { DesignDiagram } from "./design-diagram";
import type { StudioClient } from "@/lib/studio-client";

it.each(["en", "vi"] as const)("loads an isolated diagram with the chosen language: %s", async (locale) => {
  const designDiagram = vi.fn().mockResolvedValue("<html><body>&lt;b&gt;API&lt;/b&gt;</body></html>");
  const client = { designDiagram } as unknown as StudioClient;
  const { container } = render(
    <DesignDiagram
      client={client}
      projectId="project"
      artifactId="artifact"
      kind="architecture"
      locale={locale}
    />,
  );
  await waitFor(() => expect(container.querySelector("iframe")).not.toBeNull());
  const frame = container.querySelector("iframe")!;
  expect(frame.getAttribute("sandbox")).toBe("");
  expect(frame.getAttribute("referrerpolicy")).toBe("no-referrer");
  expect(frame.srcdoc).toContain("connect-src 'none'");
  expect(frame.srcdoc).toContain("script-src 'none'");
  expect(frame.srcdoc).toContain("&lt;b&gt;API&lt;/b&gt;");
  expect(designDiagram).toHaveBeenCalledWith("project", "artifact", "architecture", locale);
});

it.each(["en", "vi"] as const)("explains rendering failure without blocking the page: %s", async (locale) => {
  const client = {
    designDiagram: vi.fn().mockRejectedValue(new Error("diagram_timeout")),
  } as unknown as StudioClient;
  render(
    <DesignDiagram client={client} projectId="project" artifactId="artifact" kind="erd" locale={locale} />,
  );
  expect(screen.getByRole("status")).toHaveTextContent(locale === "vi" ? "Đang vẽ" : "Drawing");
  await waitFor(() =>
    expect(screen.getByRole("status")).toHaveTextContent(locale === "vi" ? "Xem danh sách" : "Use the list"),
  );
});

it("discards a completed request for a previous design", async () => {
  let finish!: (html: string) => void;
  const client = {
    designDiagram: vi
      .fn()
      .mockImplementationOnce(
        () =>
          new Promise<string>((resolve) => {
            finish = resolve;
          }),
      )
      .mockResolvedValue("new design"),
  } as unknown as StudioClient;
  const { rerender, container } = render(
    <DesignDiagram client={client} projectId="project" artifactId="old" kind="architecture" locale="en" />,
  );
  rerender(
    <DesignDiagram client={client} projectId="project" artifactId="new" kind="architecture" locale="en" />,
  );
  await waitFor(() => expect(container.querySelector("iframe")?.srcdoc).toContain("new design"));
  finish("old design");
  await waitFor(() => expect(container.querySelector("iframe")?.srcdoc).not.toContain("old design"));
});
