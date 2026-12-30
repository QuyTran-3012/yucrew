import { act, renderHook, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useCommand } from "./use-command";

it("keeps busy until the answer handler finishes and maps command exceptions to failed", async () => {
  const { result } = renderHook(() => useCommand());
  let finish!: () => void;
  const pending = new Promise<void>((resolve) => {
    finish = resolve;
  });
  const answer = vi.fn(async () => {
    await pending;
  });
  let running!: Promise<void>;
  act(() => {
    running = result.current.run(async () => {
      throw new Error();
    }, answer);
  });
  await waitFor(() => expect(answer).toHaveBeenCalledWith({ kind: "failed" }));
  expect(result.current.busy).toBe(true);
  await act(async () => {
    finish();
    await running;
  });
  expect(result.current.busy).toBe(false);
});
