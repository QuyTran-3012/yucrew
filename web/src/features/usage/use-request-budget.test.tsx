import { act, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { RequestView, StudioSnapshot, UsageBudget } from "@/lib/studio-client";
import { useRequestBudget } from "./use-request-budget";

const state = vi.hoisted(() => ({ projectId: "p1", snapshot: {} as object, client: { budget: vi.fn() } }));
vi.mock("@/lib/studio-provider", () => ({
  useStudio: () => ({ client: state.client, projectId: state.projectId, snapshot: state.snapshot }),
}));
afterEach(() => {
  vi.useRealTimers();
  vi.clearAllMocks();
});

it("reloads for revision and caller, and throttles changing snapshots", async () => {
  vi.useFakeTimers();
  state.projectId = "p1";
  state.snapshot = {} as StudioSnapshot;
  state.client.budget.mockResolvedValue({ funds: [], time: null });
  const request = { data: { request_id: "r1" }, revision: 1 } as RequestView;
  const { rerender, result } = renderHook(({ r }) => useRequestBudget(r), { initialProps: { r: request } });
  await act(async () => {});
  expect(state.client.budget).toHaveBeenCalledTimes(1);
  rerender({ r: { ...request, revision: 2 } });
  await act(async () => {});
  expect(state.client.budget).toHaveBeenCalledTimes(2);
  await act(async () => result.current.reload());
  expect(state.client.budget).toHaveBeenCalledTimes(3);
  state.snapshot = {};
  rerender({ r: { ...request, revision: 2 } });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(4999);
  });
  expect(state.client.budget).toHaveBeenCalledTimes(3);
  state.snapshot = {};
  rerender({ r: { ...request, revision: 2 } });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1);
  });
  expect(state.client.budget).toHaveBeenCalledTimes(4);
});

it("ignores a late response from another project", async () => {
  state.projectId = "p1";
  let resolve!: (budget: UsageBudget) => void;
  state.client.budget.mockImplementation((project: string) =>
    project === "p1"
      ? new Promise((r) => {
          resolve = r;
        })
      : Promise.resolve({ funds: [], time: null }),
  );
  const request = { data: { request_id: "r1" }, revision: 1 } as RequestView;
  const { result, rerender } = renderHook(() => useRequestBudget(request));
  state.projectId = "p2";
  rerender();
  await act(async () => {});
  const current = result.current.budget;
  await act(async () => resolve({ funds: [], time: { limitMinutes: 99, usedMinutes: 1 } }));
  expect(result.current.budget).toBe(current);
});
