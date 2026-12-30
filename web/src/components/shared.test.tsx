import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { AsyncState, useWritable } from "./async-state";
import { LiveRegionProvider, useAnnounce } from "./live-region";
import { TokenMeter } from "./token-meter";
import { TimeAgo } from "./time-ago";
afterEach(() => vi.useRealTimers());
function Write() {
  const writable = useWritable();
  return <button disabled={!writable}>Write</button>;
}
it.each([
  ["ready", false],
  ["offline", true],
  ["stale", true],
] as const)("%s preserves children and write policy", (status, disabled) => {
  render(
    <AsyncState status={status}>
      <Write />
    </AsyncState>,
  );
  expect(screen.getByRole("button", { name: "Write" })).toHaveProperty("disabled", disabled);
});
it("error hides children and retries", () => {
  const retry = vi.fn();
  render(
    <AsyncState status="error" onRetry={retry}>
      <Write />
    </AsyncState>,
  );
  expect(screen.queryByText("Write")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(retry).toHaveBeenCalledOnce();
});
function Announcer() {
  const announce = useAnnounce();
  return <button onClick={() => announce("Saved")}>Announce</button>;
}
it("batches repeated announcements", () => {
  vi.useFakeTimers();
  render(
    <LiveRegionProvider>
      <Announcer />
    </LiveRegionProvider>,
  );
  fireEvent.click(screen.getByText("Announce"));
  fireEvent.click(screen.getByText("Announce"));
  expect(screen.getByRole("status")).toHaveTextContent("");
  act(() => vi.advanceTimersByTime(2000));
  expect(screen.getByRole("status")).toHaveTextContent("Saved. Saved");
});
it("still announces while messages keep arriving", () => {
  vi.useFakeTimers();
  render(
    <LiveRegionProvider>
      <Announcer />
    </LiveRegionProvider>,
  );
  for (let i = 0; i < 3; i++) {
    fireEvent.click(screen.getByText("Announce"));
    act(() => vi.advanceTimersByTime(900));
  }
  expect(screen.getByRole("status")).toHaveTextContent("Saved. Saved. Saved");
});
it("does not show a meter for missing usage", () => {
  render(<TokenMeter used={null} limit={400000} held={null} awaiting={null} scope="Implement" />);
  expect(screen.queryByRole("meter")).not.toBeInTheDocument();
  expect(screen.getAllByText("No data")).toHaveLength(1);
});
it("shows meter values in accessible text", () => {
  render(<TokenMeter used={184000} limit={400000} held={1000} awaiting={2000} scope="Implement" />);
  expect(screen.getByRole("meter")).toHaveAttribute("aria-valuetext", expect.stringContaining("184k / 400k"));
});
it("renders a valid time element", () => {
  render(<TimeAgo value="2026-01-01T00:00:00Z" now={Date.parse("2026-01-01T00:01:00Z")} />);
  expect(screen.getByText(/1 minute ago/).closest("time")).toHaveAttribute(
    "datetime",
    "2026-01-01T00:00:00Z",
  );
});
it("announces the same text again in a later batch", () => {
  vi.useFakeTimers();
  render(
    <LiveRegionProvider>
      <Announcer />
    </LiveRegionProvider>,
  );
  fireEvent.click(screen.getByText("Announce"));
  act(() => vi.advanceTimersByTime(2000));
  expect(screen.getByRole("status")).toHaveTextContent("Saved");
  fireEvent.click(screen.getByText("Announce"));
  expect(screen.getByRole("status")).toHaveTextContent("");
  act(() => vi.advanceTimersByTime(2000));
  expect(screen.getByRole("status")).toHaveTextContent("Saved");
});
it("shows empty state with next action", () => {
  const retry = vi.fn();
  render(<AsyncState status="empty" onRetry={retry} />);
  expect(screen.getByText("Nothing here yet")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(retry).toHaveBeenCalledOnce();
});
