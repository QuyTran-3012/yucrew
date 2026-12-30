import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { AsyncState } from "@/components/async-state";
import { LocaleProvider } from "@/lib/i18n/provider";
import type { RequestView, StudioSnapshot } from "@/lib/studio-client";
import { Timeline, type TraceRow } from "./timeline";

function row(stageId: string, status: string, index: number, taskKey: string | null = null): TraceRow {
  return {
    step: { stageId, taskKey, skipped: false, reason: null },
    runs: [{ data: { stage_run_id: stageId, status } }],
    attempts: [],
    index,
  } as unknown as TraceRow;
}

function view(status: "ready" | "stale") {
  return (
    <LocaleProvider>
      <AsyncState status={status}>
        <Timeline
          groups={[[row("intake", "succeeded", 0)], [row("plan", "running", 1)]]}
          request={{ cursor: 1, data: { request_id: "r", status: "running" } } as RequestView}
          snapshot={{ gates: [], tasks: [] } as unknown as StudioSnapshot}
          unknownSelection={false}
          currentRef={undefined}
          select={vi.fn()}
        />
      </AsyncState>
    </LocaleProvider>
  );
}

it("spins only the step that is running, and only while the connection is live", () => {
  const { rerender } = render(view("ready"));
  const [done, running] = screen.getAllByRole("listitem");
  expect(done.querySelector(".animate-spin")).toBeNull();
  expect(running.querySelector(".animate-spin")).not.toBeNull();
  rerender(view("stale"));
  expect(screen.getAllByRole("listitem")[1].querySelector(".animate-spin")).toBeNull();
});

function tasks(status: "ready" | "stale" = "ready", request: Partial<RequestView["data"]> = {}) {
  return (
    <LocaleProvider>
      <AsyncState status={status}>
        <Timeline
          groups={[
            [row("plan", "succeeded", 0)],
            [row("implement", "succeeded", 1, "TASK-1")],
            [row("verify", "succeeded", 2, "TASK-1")],
            [row("implement", "running", 3, "TASK-2")],
            [row("verify", "queued", 4, "TASK-2")],
            [row("implement", "queued", 5, "TASK-3")],
            [row("implement", "failed", 6, "TASK-4")],
          ]}
          request={{ cursor: 3, data: { request_id: "r", status: "running", ...request } } as RequestView}
          snapshot={
            {
              gates: [],
              tasks: [
                { title: "Save expenses", data: { request_id: "r", key: "TASK-2" } },
                { title: "Another request", data: { request_id: "x", key: "TASK-1" } },
              ],
            } as unknown as StudioSnapshot
          }
          unknownSelection={false}
          currentRef={undefined}
          select={vi.fn()}
        />
      </AsyncState>
    </LocaleProvider>
  );
}

it("opens the running and failed tasks and folds the finished and waiting ones", () => {
  render(tasks());
  const header = (name: RegExp) => screen.getByRole("button", { name });
  expect(header(/^TASK-1 ?2 of 2 steps/)).toHaveAttribute("aria-expanded", "false");
  expect(header(/^TASK-2 · Save expenses/)).toHaveAttribute("aria-expanded", "true");
  expect(header(/^TASK-3/)).toHaveAttribute("aria-expanded", "false");
  expect(header(/^TASK-4/)).toHaveAttribute("aria-expanded", "true");
  expect(screen.queryByRole("list", { name: "TASK-1" })).toBeNull();
  fireEvent.click(header(/^TASK-1/));
  expect(within(screen.getByRole("list", { name: "TASK-1" })).getAllByRole("listitem")).toHaveLength(2);
  fireEvent.click(header(/^TASK-2/));
  expect(screen.queryByRole("list", { name: "TASK-2" })).toBeNull();
});

it("opens and folds every task at once", () => {
  render(tasks());
  fireEvent.click(screen.getByRole("button", { name: "Expand all tasks" }));
  expect(screen.getAllByRole("list", { name: /^TASK-/ })).toHaveLength(4);
  fireEvent.click(screen.getByRole("button", { name: "Collapse all tasks" }));
  expect(screen.queryAllByRole("list", { name: /^TASK-/ })).toHaveLength(0);
});

it("moves light over the name of the running task only while the connection is live", () => {
  const { rerender } = render(tasks());
  expect(screen.getByText(/^TASK-2 · Save expenses$/)).toHaveClass("shimmer-text");
  expect(screen.getByText(/^TASK-1$/)).not.toHaveClass("shimmer-text");
  rerender(tasks("stale"));
  expect(screen.getByText(/^TASK-2 · Save expenses$/)).not.toHaveClass("shimmer-text");
});

it.each([
  ["en", "Split from TASK-1", "Split"],
  ["vi", "Tách từ TASK-1", "Đã chia nhỏ"],
] as const)("keeps split history in %s", (locale, piece, retired) => {
  localStorage.setItem("aegisflow.locale", locale);
  render(
    <LocaleProvider>
      <AsyncState status="ready">
        <Timeline
          groups={[[row("implement", "failed", 0, "TASK-1")], [row("implement", "queued", 1, "TASK-2")]]}
          request={
            {
              cursor: 1,
              data: { request_id: "r", status: "running" },
              plans: [{ refinement: { pieces: [{ taskKey: "TASK-2", splitFrom: "TASK-1" }] } }],
            } as unknown as RequestView
          }
          snapshot={{ gates: [], tasks: [] } as unknown as StudioSnapshot}
          unknownSelection={false}
          select={vi.fn()}
          currentRef={undefined}
        />
      </AsyncState>
    </LocaleProvider>,
  );
  expect(screen.getByText(piece)).toBeVisible();
  expect(screen.getByText(retired, { exact: true })).toBeVisible();
  localStorage.removeItem("aegisflow.locale");
});
