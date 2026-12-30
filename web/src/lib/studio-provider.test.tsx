import { act, render, screen, waitFor, cleanup, renderHook } from "@testing-library/react";
import { hydrateRoot } from "react-dom/client";
import { renderToString } from "react-dom/server";
import { afterEach, expect, it, vi } from "vitest";
import { StudioProvider, useStudio, useCommandIntent } from "./studio-provider";
import { createHarness } from "./fixture/test-harness";
import type { CommandResult } from "./studio-client";
afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.restoreAllMocks();
});
function Probe() {
  const s = useStudio();
  return (
    <output>
      {s.status}:{s.projectId}:{s.snapshot?.streamSeq ?? "none"}
    </output>
  );
}
it("renders identical loading markup on server and first client render", async () => {
  const h = createHarness();
  const view = (
    <StudioProvider client={h.client} initialProjectId={h.projectId}>
      <Probe />
    </StudioProvider>
  );
  const server = renderToString(view);
  const observed: string[] = [];
  function Observe() {
    const s = useStudio();
    observed.push(s.status);
    return <Probe />;
  }
  render(
    <StudioProvider client={h.client} initialProjectId={h.projectId}>
      <Observe />
    </StudioProvider>,
  );
  expect(server).toContain("loading");
  expect(observed[0]).toBe("loading");
  await screen.findByText(/^ready:/);
});
for (const scenario of [
  "loading",
  "empty",
  "error",
  "offline",
  "stale",
  "pending",
  "lost-response",
] as const) {
  it(`exposes scenario ${scenario}`, async () => {
    const h = createHarness({ scenario });
    render(
      <StudioProvider client={h.client} initialProjectId={h.projectId} scenario={scenario}>
        <Probe />
      </StudioProvider>,
    );
    await screen.findByText(
      new RegExp(`^${["pending", "lost-response"].includes(scenario) ? "ready" : scenario}:`),
    );
  });
}
it("resyncs a gap without resending and unsubscribes", async () => {
  const h = createHarness();
  const subscribe = vi.spyOn(h.client, "subscribe");
  const write = vi.spyOn(h.client, "decide");
  const view = render(
    <StudioProvider client={h.client} initialProjectId={h.projectId}>
      <Probe />
    </StudioProvider>,
  );
  await screen.findByText(/^ready:/);
  await act(() => h.createStreamGap());
  await waitFor(() => expect(screen.getByText(/^ready:/).textContent).toContain(String(h.currentSequence())));
  expect(write).not.toHaveBeenCalled();
  expect(subscribe).toHaveBeenCalled();
  view.unmount();
  expect(h.listenerCount()).toBe(0);
});
it("switches project and follows online/offline events", async () => {
  const h = createHarness({ allProjects: true });
  const { result } = renderHook(useStudio, {
    wrapper: ({ children }) => (
      <StudioProvider client={h.client} initialProjectId={h.projectId}>
        {children}
      </StudioProvider>
    ),
  });
  await waitFor(() => expect(result.current.status).toBe("ready"));
  act(() => result.current.setProject(h.foreignProjectId));
  await waitFor(() => expect(result.current.snapshot?.projectId).toBe(h.foreignProjectId));
  act(() => window.dispatchEvent(new Event("offline")));
  expect(result.current.status).toBe("offline");
  act(() => window.dispatchEvent(new Event("online")));
  await waitFor(() => expect(result.current.status).toBe("ready"));
});
it("reuses intent key after a lost response, changes it for an edit", async () => {
  const keys: string[] = [];
  let drop = true;
  const send = async (input: {
    title: string;
    idempotencyKey: string;
  }): Promise<CommandResult<{ key: string }>> => {
    keys.push(input.idempotencyKey);
    if (drop) {
      drop = false;
      throw new Error("response_lost");
    }
    return { kind: "recorded", value: { key: "REQ-1" } };
  };
  const { result } = renderHook(() => useCommandIntent<{ title: string }, { key: string }>(send));
  await expect(result.current({ title: "first" })).rejects.toThrow("response_lost");
  await result.current({ title: "first" });
  expect(keys[1]).toBe(keys[0]);
  await result.current({ title: "edited" });
  expect(keys[2]).not.toBe(keys[0]);
});

it("hydrates the server markup without recoverable errors", async () => {
  const h = createHarness();
  const app = (
    <StudioProvider client={h.client} initialProjectId={h.projectId}>
      <Probe />
    </StudioProvider>
  );
  const container = document.createElement("div");
  container.innerHTML = renderToString(app);
  document.body.append(container);
  const recover = vi.fn();
  const root = hydrateRoot(container, app, { onRecoverableError: recover });
  await waitFor(() => expect(container.textContent).toMatch(/^ready:/));
  expect(recover).not.toHaveBeenCalled();
  act(() => root.unmount());
  container.remove();
});

it("uses the first readable project and exposes the entire catalog", async () => {
  const h = createHarness({ allProjects: true });
  const list = vi.spyOn(h.client, "listProjects").mockResolvedValue([
    { projectId: h.foreignProjectId, name: "Agent Kit" },
    { projectId: h.projectId, name: "Notes" },
  ]);
  const { result } = renderHook(useStudio, {
    wrapper: ({ children }) => <StudioProvider client={h.client}>{children}</StudioProvider>,
  });
  await waitFor(() => expect(result.current.status).toBe("ready"));
  expect(result.current.projectId).toBe(h.foreignProjectId);
  expect(result.current.projects).toEqual(await h.client.listProjects());
  expect(list).toHaveBeenCalled();
});
it("persists a readable project across remounts and hydrates a stored choice", async () => {
  const h = createHarness({ allProjects: true });
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <StudioProvider client={h.client}>{children}</StudioProvider>
  );
  const first = renderHook(useStudio, { wrapper });
  await waitFor(() => expect(first.result.current.status).toBe("ready"));
  act(() => first.result.current.setProject(h.foreignProjectId));
  await waitFor(() => expect(first.result.current.snapshot?.projectId).toBe(h.foreignProjectId));
  expect(localStorage.getItem("aegisflow.project")).toBe(h.foreignProjectId);
  first.unmount();
  const app = (
    <StudioProvider client={h.client}>
      <Probe />
    </StudioProvider>
  );
  const container = document.createElement("div");
  container.innerHTML = renderToString(app);
  document.body.append(container);
  const recover = vi.fn();
  const root = hydrateRoot(container, app, { onRecoverableError: recover });
  await waitFor(() => expect(container.textContent).toContain(`ready:${h.foreignProjectId}:`));
  expect(recover).not.toHaveBeenCalled();
  act(() => root.unmount());
  container.remove();
});
for (const mode of ["unknown", "throw"] as const) {
  it(`ignores a ${mode} stored project choice`, async () => {
    localStorage.setItem("aegisflow.project", "unreadable-project");
    if (mode === "throw")
      vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
        throw new Error("storage unavailable");
      });
    const h = createHarness();
    const { result } = renderHook(useStudio, {
      wrapper: ({ children }) => <StudioProvider client={h.client}>{children}</StudioProvider>,
    });
    await waitFor(() => expect(result.current.status).toBe("ready"));
    expect(result.current.projectId).toBe(h.projectId);
  });
}
it("follows storage changes and keeps a session choice if saving it throws", async () => {
  const h = createHarness({ allProjects: true });
  const { result } = renderHook(useStudio, {
    wrapper: ({ children }) => <StudioProvider client={h.client}>{children}</StudioProvider>,
  });
  await waitFor(() => expect(result.current.status).toBe("ready"));
  act(() => {
    localStorage.setItem("aegisflow.project", h.foreignProjectId);
    window.dispatchEvent(new StorageEvent("storage", { key: "aegisflow.project" }));
  });
  await waitFor(() => expect(result.current.snapshot?.projectId).toBe(h.foreignProjectId));
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("storage unavailable");
  });
  act(() => result.current.setProject(h.projectId));
  await waitFor(() => expect(result.current.snapshot?.projectId).toBe(h.projectId));
  act(() => result.current.setProject("unreadable"));
  expect(result.current.projectId).toBe(h.projectId);
});
it("loads the catalog again on refresh after it failed", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "listProjects").mockRejectedValueOnce(new Error("unreachable"));
  const { result } = renderHook(useStudio, {
    wrapper: ({ children }) => <StudioProvider client={h.client}>{children}</StudioProvider>,
  });
  await waitFor(() => expect(result.current.status).toBe("error"));
  await act(() => result.current.refresh());
  await waitFor(() => expect(result.current.status).toBe("ready"));
});

it("retains this project's snapshot and sync time after a failed refresh", async () => {
  const h = createHarness();
  const { result } = renderHook(useStudio, {
    wrapper: ({ children }) => <StudioProvider client={h.client}>{children}</StudioProvider>,
  });
  await waitFor(() => expect(result.current.status).toBe("ready"));
  const previous = result.current.snapshot;
  const synced = result.current.lastSyncedAt;
  vi.spyOn(h.client, "snapshot").mockRejectedValueOnce(new Error("unreachable"));
  await act(() => result.current.refresh());
  expect(result.current.status).toBe("stale");
  expect(result.current.snapshot).toBe(previous);
  expect(result.current.lastSyncedAt).toBe(synced);
});
it("never retains another project's data when its initial fetch fails", async () => {
  const h = createHarness({ allProjects: true });
  const { result } = renderHook(useStudio, {
    wrapper: ({ children }) => <StudioProvider client={h.client}>{children}</StudioProvider>,
  });
  await waitFor(() => expect(result.current.status).toBe("ready"));
  vi.spyOn(h.client, "snapshot").mockRejectedValueOnce(new Error("unreachable"));
  act(() => result.current.setProject(h.foreignProjectId));
  await waitFor(() => expect(result.current.status).toBe("error"));
  expect(result.current.snapshot).toBeNull();
});

it("keeps old data and its time after onStale fails and recovers", async () => {
  const h = createHarness();
  let stale: (() => void) | undefined;
  vi.spyOn(h.client, "subscribe").mockImplementation((_p, _s, _change, onStale) => {
    stale = onStale;
    return () => {};
  });
  const { result } = renderHook(useStudio, {
    wrapper: ({ children }) => (
      <StudioProvider source="api" client={h.client}>
        {children}
      </StudioProvider>
    ),
  });
  await waitFor(() => expect(result.current.status).toBe("ready"));
  const snapshot = result.current.snapshot;
  const time = result.current.lastSyncedAt;
  vi.spyOn(h.client, "snapshot").mockRejectedValueOnce(new Error("unreachable"));
  act(() => stale?.());
  await waitFor(() => expect(result.current.status).toBe("stale"));
  expect(result.current.snapshot).toBe(snapshot);
  expect(result.current.lastSyncedAt).toBe(time);
  await act(async () => {
    stale?.();
  });
  await waitFor(() => expect(result.current.status).toBe("ready"));
});

it("says nothing about a drop that is repaired at once, and reports one that lasts", async () => {
  const h = createHarness();
  let stale: (() => void) | undefined;
  vi.spyOn(h.client, "subscribe").mockImplementation((_p, _s, _change, onStale) => {
    stale = onStale;
    return () => {};
  });
  const seen: string[] = [];
  const { result } = renderHook(
    () => {
      const value = useStudio();
      seen.push(value.status);
      return value;
    },
    {
      wrapper: ({ children }) => (
        <StudioProvider source="api" client={h.client}>
          {children}
        </StudioProvider>
      ),
    },
  );
  await waitFor(() => expect(result.current.status).toBe("ready"));
  await act(async () => stale?.());
  expect(seen).not.toContain("stale");
  vi.spyOn(h.client, "snapshot").mockImplementation(() => new Promise(() => {}));
  vi.useFakeTimers();
  act(() => stale?.());
  expect(result.current.status).toBe("ready");
  act(() => vi.advanceTimersByTime(8000));
  expect(result.current.status).toBe("stale");
  vi.useRealTimers();
});

it("loads the first snapshot again by itself after it failed", async () => {
  vi.useFakeTimers();
  const h = createHarness();
  vi.spyOn(h.client, "snapshot").mockRejectedValueOnce(new Error("unreachable"));
  const { result } = renderHook(useStudio, {
    wrapper: ({ children }) => (
      <StudioProvider source="api" client={h.client}>
        {children}
      </StudioProvider>
    ),
  });
  await act(() => vi.advanceTimersByTimeAsync(100));
  expect(result.current.status).toBe("error");
  await act(() => vi.advanceTimersByTimeAsync(5000));
  expect(result.current.status).toBe("ready");
  vi.useRealTimers();
});

it("accepts a lower sequence delivered after an API restore", async () => {
  const h = createHarness();
  let change: ((snapshot: Awaited<ReturnType<typeof h.client.snapshot>>) => void) | undefined;
  vi.spyOn(h.client, "subscribe").mockImplementation((_p, _s, onChange) => {
    change = onChange;
    return () => {};
  });
  const { result } = renderHook(useStudio, {
    wrapper: ({ children }) => (
      <StudioProvider source="api" client={h.client}>
        {children}
      </StudioProvider>
    ),
  });
  await waitFor(() => expect(result.current.status).toBe("ready"));
  const restored = { ...result.current.snapshot!, streamSeq: -1 };
  act(() => change?.(restored));
  expect(result.current.snapshot).toBe(restored);
});
it("does not touch fixture storage in api mode, even when localStorage holds a fixture", async () => {
  localStorage.setItem("aegisflow.fixture", "fixture-marker");
  const read = vi.spyOn(Storage.prototype, "getItem");
  const write = vi.spyOn(Storage.prototype, "setItem");
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValue(
        new Response(JSON.stringify([]), { status: 200, headers: { "Content-Type": "application/json" } }),
      ),
  );
  const { result } = renderHook(useStudio, {
    wrapper: ({ children }) => <StudioProvider source="api">{children}</StudioProvider>,
  });
  await waitFor(() => expect(result.current.status).toBe("empty"));
  expect(read.mock.calls.every(([key]) => key === "aegisflow.project")).toBe(true);
  expect(write).not.toHaveBeenCalled();
  vi.unstubAllGlobals();
});
it("reopens the subscription after the initial snapshot fails and is retried", async () => {
  const h = createHarness();
  vi.spyOn(h.client, "snapshot").mockRejectedValueOnce(new Error("offline"));
  const subscribe = vi.spyOn(h.client, "subscribe");
  const { result } = renderHook(useStudio, {
    wrapper: ({ children }) => (
      <StudioProvider source="api" client={h.client}>
        {children}
      </StudioProvider>
    ),
  });
  await waitFor(() => expect(result.current.status).toBe("error"));
  await act(() => result.current.refresh());
  await waitFor(() => expect(result.current.status).toBe("ready"));
  expect(subscribe).toHaveBeenCalledTimes(1);
});

it("does not overwrite a newer stream update with an earlier sync response", async () => {
  const h = createHarness();
  let change: ((s: Awaited<ReturnType<typeof h.client.snapshot>>) => void) | undefined;
  vi.spyOn(h.client, "subscribe").mockImplementation((_p, _s, callback) => {
    change = callback;
    return () => {};
  });
  const { result } = renderHook(useStudio, {
    wrapper: ({ children }) => (
      <StudioProvider source="api" client={h.client}>
        {children}
      </StudioProvider>
    ),
  });
  await waitFor(() => expect(result.current.status).toBe("ready"));
  const old = result.current.snapshot!;
  let resolve!: (s: typeof old) => void;
  vi.spyOn(h.client, "snapshot").mockReturnValueOnce(
    new Promise((r) => {
      resolve = r;
    }),
  );
  let pending!: Promise<void>;
  act(() => {
    pending = result.current.refresh();
  });
  const newer = { ...old, streamSeq: old.streamSeq + 1 };
  act(() => change?.(newer));
  await act(async () => {
    resolve(old);
    await pending;
  });
  expect(result.current.snapshot).toBe(newer);
});

it("sends the user to login with a safe return path when the session ends", async () => {
  const navigation = vi
    .spyOn(await import("@/features/session/navigate"), "navigate")
    .mockImplementation(() => {});
  history.replaceState(null, "", "/requests?view=all");
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const listeners = new Map<string, (event: MessageEvent<string>) => void>();
  class FakeStream {
    readyState = 1;
    onopen = null;
    onerror = null;
    close() {}
    addEventListener(type: string, listener: (event: MessageEvent<string>) => void) {
      listeners.set(type, listener);
    }
  }
  vi.stubGlobal("EventSource", FakeStream);
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockImplementation(async (url: string) =>
        Response.json(url.endsWith("/projects") ? [{ projectId: h.projectId, name: "Notes" }] : snapshot),
      ),
  );
  render(
    <StudioProvider source="api">
      <Probe />
    </StudioProvider>,
  );
  await screen.findByText(/^ready:/);
  await waitFor(() => expect(listeners.has("closed")).toBe(true));
  act(() => {
    listeners.get("closed")?.({ type: "closed", data: "{}" } as MessageEvent<string>);
  });
  expect(navigation).toHaveBeenCalledTimes(1);
  expect(navigation).toHaveBeenCalledWith(`/login?next=${encodeURIComponent("/requests?view=all")}`);
  expect(screen.queryByText(/^ready:/)).not.toBeInTheDocument();
  vi.unstubAllGlobals();
});

it("subscribes after the first snapshot fails and the browser comes online", async () => {
  const h = createHarness();
  const original = h.client.snapshot.bind(h.client);
  vi.spyOn(h.client, "snapshot").mockRejectedValueOnce(new Error("offline")).mockImplementation(original);
  const unsubscribe = vi.fn();
  const subscribe = vi.spyOn(h.client, "subscribe").mockReturnValue(unsubscribe);
  const view = render(
    <StudioProvider client={h.client} initialProjectId={h.projectId}>
      <Probe />
    </StudioProvider>,
  );
  await screen.findByText(/^error:/);
  act(() => window.dispatchEvent(new Event("online")));
  await waitFor(() => expect(subscribe).toHaveBeenCalledOnce());
  view.unmount();
  expect(unsubscribe).toHaveBeenCalledOnce();
});

it("subscribes only once when refreshes race the first snapshot", async () => {
  const h = createHarness();
  const original = h.client.snapshot.bind(h.client);
  let release!: () => void;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  vi.spyOn(h.client, "snapshot").mockImplementation(async (id) => {
    await pending;
    return original(id);
  });
  const unsubscribe = vi.fn();
  const subscribe = vi.spyOn(h.client, "subscribe").mockReturnValue(unsubscribe);
  const { result, unmount } = renderHook(useStudio, {
    wrapper: ({ children }) => (
      <StudioProvider client={h.client} initialProjectId={h.projectId}>
        {children}
      </StudioProvider>
    ),
  });
  await waitFor(() => expect(h.client.snapshot).toHaveBeenCalled());
  act(() => {
    void result.current.refresh();
    void result.current.refresh();
  });
  await act(async () => {
    release();
    await pending;
  });
  await waitFor(() => expect(subscribe).toHaveBeenCalledOnce());
  unmount();
  expect(unsubscribe).toHaveBeenCalledOnce();
});

it("keeps the running attempt when the answer about the old attempt lands last", async () => {
  const h = createHarness();
  const base = await h.client.snapshot(h.projectId);
  const seed = base.attempts[0];
  const at = (streamSeq: number, generation: number, error_kind: "quota" | null) => ({
    ...base,
    streamSeq,
    attempts: [{ ...seed, data: { ...seed.data, attempt_id: `a${generation}`, generation, error_kind } }],
  });
  const answers: ((value: typeof base) => void)[] = [];
  vi.spyOn(h.client, "subscribe").mockReturnValue(() => {});
  vi.spyOn(h.client, "snapshot").mockResolvedValueOnce(at(5, 1, null));
  const { result } = renderHook(useStudio, {
    wrapper: ({ children }) => (
      <StudioProvider source="api" client={h.client}>
        {children}
      </StudioProvider>
    ),
  });
  await waitFor(() => expect(result.current.status).toBe("ready"));
  vi.spyOn(h.client, "snapshot").mockImplementation(() => new Promise((resolve) => answers.push(resolve)));
  let slow!: Promise<void>, fast!: Promise<void>;
  act(() => {
    slow = result.current.refresh();
    fast = result.current.refresh();
  });
  await act(async () => {
    answers[1](at(8, 2, null));
    await fast;
  });
  await act(async () => {
    answers[0](at(6, 1, "quota"));
    await slow;
  });
  expect(result.current.snapshot?.streamSeq).toBe(8);
  expect(
    result.current.snapshot?.attempts.map((item) => [item.data.generation, item.data.error_kind]),
  ).toEqual([[2, null]]);
});
