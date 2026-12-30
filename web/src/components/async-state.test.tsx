import { useEffect } from "react";
import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AsyncState } from "./async-state";
describe("async state", () => {
  afterEach(() => vi.useRealTimers());
  it("delays the loading indicator", () => {
    vi.useFakeTimers();
    render(<AsyncState status="loading" />);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    act(() => vi.advanceTimersByTime(300));
    expect(screen.getByRole("status", { name: "Loading" })).toBeInTheDocument();
  });
  it("keeps last content visible offline", () => {
    render(
      <AsyncState status="offline">
        <p>Saved content</p>
      </AsyncState>,
    );
    expect(screen.getByText("Saved content")).toBeInTheDocument();
    expect(screen.getByText(/Last synced: No data/)).toBeInTheDocument();
  });
});
it("keeps the page mounted while the connection drops and returns", () => {
  const mounted = vi.fn();
  function Page() {
    useEffect(() => void mounted(), []);
    return <input aria-label="Draft" />;
  }
  const view = (status: "ready" | "stale" | "offline") => (
    <AsyncState status={status}>
      <Page />
    </AsyncState>
  );
  const { rerender } = render(view("ready"));
  const field = screen.getByLabelText("Draft");
  for (const status of ["stale", "ready", "offline", "ready"] as const) rerender(view(status));
  expect(screen.getByLabelText("Draft")).toBe(field);
  expect(mounted).toHaveBeenCalledOnce();
});
it("offers retry while stale", () => {
  const retry = vi.fn();
  render(<AsyncState status="stale" onRetry={retry} />);
  screen.getByRole("button", { name: "Try again" }).click();
  expect(retry).toHaveBeenCalledOnce();
});
