import { describe, expect, it, vi } from "vitest";
import { createEventStream, type EventSourceLike } from "./event-stream";
import type { StudioSnapshot } from "../studio-client";

class Source implements EventSourceLike {
  readyState = 1;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;
  listeners = new Map<string, (event: MessageEvent<string>) => void>();
  close() {
    this.closed = true;
    this.readyState = 2;
  }
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void) {
    this.listeners.set(type, listener);
  }
  emit(type: string, data: unknown, id = "") {
    this.listeners.get(type)?.({ type, data: JSON.stringify(data), lastEventId: id } as MessageEvent<string>);
  }
}
const snap = (streamSeq: number) => ({ streamSeq }) as StudioSnapshot;

describe("event stream", () => {
  it("reloads the snapshot on resync and reopens from its streamSeq", async () => {
    const sources: Source[] = [];
    const urls: string[] = [];
    const load = vi.fn().mockResolvedValue(snap(4));
    const stream = createEventStream({
      origin: "http://localhost",
      eventSource: (url) => {
        urls.push(url);
        const source = new Source();
        sources.push(source);
        return source;
      },
      snapshot: load,
    });
    stream.subscribe("p", 1, { onChange: () => {} });
    sources[0].emit("resync", { reason: "cursor_expired" });
    await vi.waitFor(() => expect(sources).toHaveLength(2));
    expect(load).toHaveBeenCalled();
    expect(sources[1].closed).toBe(false);
    expect(urls[1]).toContain("after=4");
  });

  it("keeps ordered events received during a snapshot and refreshes again", async () => {
    const source = new Source();
    let resolve!: (value: StudioSnapshot) => void;
    const load = vi
      .fn()
      .mockReturnValueOnce(
        new Promise<StudioSnapshot>((r) => {
          resolve = r;
        }),
      )
      .mockResolvedValue(snap(8));
    const change = vi.fn();
    const stale = vi.fn();
    const stream = createEventStream({
      origin: "http://localhost",
      eventSource: () => source,
      snapshot: load,
    });
    stream.subscribe("p", 5, { onChange: change, onStale: stale });
    source.emit("change", {}, "6");
    source.emit("change", {}, "7");
    source.emit("change", {}, "8");
    resolve(snap(6));
    await vi.waitFor(() => expect(change).toHaveBeenCalledWith(snap(8)));
    expect(stale).not.toHaveBeenCalled();
    source.emit("change", {}, "9");
    expect(stale).not.toHaveBeenCalled();
  });

  it("does not refresh a gap until an explicit snapshot", async () => {
    const source = new Source();
    const load = vi.fn().mockResolvedValue(snap(3));
    const stale = vi.fn();
    const stream = createEventStream({
      origin: "http://localhost",
      eventSource: () => source,
      snapshot: load,
    });
    stream.subscribe("p", 1, { onChange: () => {}, onStale: stale });
    source.emit("change", {}, "3");
    await Promise.resolve();
    expect(load).not.toHaveBeenCalled();
    expect(stale).toHaveBeenCalledOnce();
    expect(stream.isLocked("p")).toBe(true);
  });

  it("ignores an older snapshot after a newer snapshot", async () => {
    const source = new Source();
    let resolve!: (value: StudioSnapshot) => void;
    const load = vi.fn().mockReturnValue(
      new Promise<StudioSnapshot>((r) => {
        resolve = r;
      }),
    );
    const change = vi.fn();
    const stream = createEventStream({
      origin: "http://localhost",
      eventSource: () => source,
      snapshot: load,
    });
    stream.subscribe("p", 5, { onChange: change });
    source.emit("change", {}, "6");
    stream.noteSnapshot("p", snap(8));
    resolve(snap(6));
    await Promise.resolve();
    expect(change).not.toHaveBeenCalled();
    expect(stream.isLocked("p")).toBe(false);
    source.emit("change", {}, "9");
    expect(stream.isLocked("p")).toBe(false);
  });

  it("waits for an in-flight snapshot before reopening after resync", async () => {
    const sources: Source[] = [];
    const urls: string[] = [];
    let resolve!: (value: StudioSnapshot) => void;
    const stream = createEventStream({
      origin: "http://localhost",
      eventSource: (url) => {
        urls.push(url);
        const s = new Source();
        sources.push(s);
        return s;
      },
      snapshot: () =>
        new Promise<StudioSnapshot>((r) => {
          resolve = r;
        }),
    });
    stream.subscribe("p", 1, { onChange: () => {} });
    sources[0].emit("change", {}, "2");
    sources[0].emit("resync", {});
    await Promise.resolve();
    expect(sources).toHaveLength(1);
    resolve(snap(2));
    await vi.waitFor(() => expect(sources).toHaveLength(2));
    expect(urls[1]).toContain("after=2");
  });

  it("does not deliver or reopen after unsubscribe during refresh", async () => {
    const source = new Source();
    let resolve!: (value: StudioSnapshot) => void;
    const change = vi.fn();
    const factory = vi.fn(() => source);
    const stream = createEventStream({
      origin: "http://localhost",
      eventSource: factory,
      snapshot: () =>
        new Promise<StudioSnapshot>((r) => {
          resolve = r;
        }),
    });
    const stop = stream.subscribe("p", 1, { onChange: change });
    source.emit("resync", {});
    stop();
    resolve(snap(2));
    await Promise.resolve();
    await Promise.resolve();
    expect(change).not.toHaveBeenCalled();
    expect(factory).toHaveBeenCalledOnce();
  });

  it("retries a failed resync snapshot before reopening", async () => {
    vi.useFakeTimers();
    try {
      const sources: Source[] = [];
      const urls: string[] = [];
      const load = vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValue(snap(4));
      const stream = createEventStream({
        origin: "http://localhost",
        eventSource: (url) => {
          urls.push(url);
          const source = new Source();
          sources.push(source);
          return source;
        },
        snapshot: load,
      });
      const stop = stream.subscribe("p", 1, { onChange: () => {} });
      sources[0].emit("resync", {});
      await vi.advanceTimersByTimeAsync(0);
      expect(sources).toHaveLength(1);
      await vi.advanceTimersByTimeAsync(1000);
      expect(sources).toHaveLength(2);
      expect(urls[1]).toContain("after=4");
      stop();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps a gap locked when an earlier refresh completes", async () => {
    const source = new Source();
    let resolve!: (value: StudioSnapshot) => void;
    const stream = createEventStream({
      origin: "http://localhost",
      eventSource: () => source,
      snapshot: () =>
        new Promise<StudioSnapshot>((r) => {
          resolve = r;
        }),
    });
    const stop = stream.subscribe("p", 1, { onChange: () => {} });
    source.emit("change", {}, "2");
    source.emit("change", {}, "4");
    resolve(snap(4));
    await Promise.resolve();
    expect(stream.isLocked("p")).toBe(true);
    stream.noteSnapshot("p", snap(4));
    expect(stream.isLocked("p")).toBe(false);
    stop();
  });

  it("waits for an in-flight refresh when the closed timer fires", async () => {
    vi.useFakeTimers();
    try {
      const sources: Source[] = [];
      const urls: string[] = [];
      let resolve!: (value: StudioSnapshot) => void;
      const stream = createEventStream({
        origin: "http://localhost",
        eventSource: (url) => {
          urls.push(url);
          const source = new Source();
          sources.push(source);
          return source;
        },
        snapshot: () =>
          new Promise<StudioSnapshot>((r) => {
            resolve = r;
          }),
      });
      const stop = stream.subscribe("p", 1, { onChange: () => {} });
      sources[0].emit("change", {}, "2");
      sources[0].readyState = 2;
      sources[0].onerror?.();
      await vi.advanceTimersByTimeAsync(1000);
      expect(sources).toHaveLength(1);
      resolve(snap(2));
      await vi.advanceTimersByTimeAsync(0);
      expect(urls[1]).toContain("after=2");
      stop();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("follows a server whose sequence went back, such as after a restore", async () => {
    const sources: Source[] = [];
    const urls: string[] = [];
    const change = vi.fn();
    const stream = createEventStream({
      origin: "http://localhost",
      eventSource: (url) => {
        urls.push(url);
        sources.push(new Source());
        return sources.at(-1)!;
      },
      snapshot: async () => snap(5),
    });
    stream.noteSnapshot("p", snap(100));
    const stop = stream.subscribe("p", 100, { onChange: change });
    sources[0].emit("resync", { reason: "cursor_ahead" });
    await vi.waitFor(() => expect(sources).toHaveLength(2));
    expect(urls[1]).toContain("after=5");
    expect(change).toHaveBeenCalledWith(snap(5));
    expect(stream.isLocked("p")).toBe(false);
    stop();
  });

  it("recovers from a gap that is followed by a resync", async () => {
    const sources: Source[] = [];
    const stream = createEventStream({
      origin: "http://localhost",
      eventSource: () => {
        sources.push(new Source());
        return sources.at(-1)!;
      },
      snapshot: async () => snap(9),
    });
    const stop = stream.subscribe("p", 1, { onChange: () => {} });
    sources[0].emit("change", {}, "7");
    sources[0].emit("resync", { reason: "cursor_expired" });
    await vi.waitFor(() => expect(sources).toHaveLength(2));
    expect(stream.isLocked("p")).toBe(false);
    stop();
  });

  it("reports session end once and closes the stream", () => {
    const source = new Source();
    const ended = vi.fn();
    const stream = createEventStream({
      origin: "http://localhost",
      eventSource: () => source,
      snapshot: async () => snap(1),
      onSessionEnded: ended,
    });
    stream.subscribe("p", 1, { onChange: () => {} });
    source.emit("closed", { reason: "session_ended" });
    source.emit("closed", { reason: "session_ended" });
    expect(source.closed).toBe(true);
    expect(ended).toHaveBeenCalledOnce();
  });

  it("closes the EventSource when the last subscriber leaves", () => {
    const source = new Source();
    const stream = createEventStream({
      origin: "http://localhost",
      eventSource: () => source,
      snapshot: async () => snap(1),
    });
    const stop = stream.subscribe("p", 1, { onChange: () => {} });
    stop();
    expect(source.closed).toBe(true);
  });

  it("marks a connecting error stale and marks it stale again on open", () => {
    const source = new Source();
    const stale = vi.fn();
    const stream = createEventStream({
      origin: "http://localhost",
      eventSource: () => source,
      snapshot: async () => snap(1),
    });
    stream.subscribe("p", 1, { onChange: () => {}, onStale: stale });
    source.readyState = 0;
    source.onerror?.();
    source.onerror?.();
    expect(stale).toHaveBeenCalledOnce();
    source.onopen?.();
    expect(stale).toHaveBeenCalledTimes(2);
  });

  it("retries a closed error with the specified backoff", async () => {
    vi.useFakeTimers();
    try {
      const sources: Source[] = [];
      const load = vi.fn().mockResolvedValue(snap(2));
      const stream = createEventStream({
        origin: "http://localhost",
        eventSource: () => {
          const source = new Source();
          sources.push(source);
          return source;
        },
        snapshot: load,
      });
      stream.subscribe("p", 1, { onChange: () => {} });
      for (const [index, wait] of [1000, 2000, 5000, 10000, 30000, 30000].entries()) {
        sources[index].readyState = 2;
        sources[index].onerror?.();
        await vi.advanceTimersByTimeAsync(wait - 1);
        expect(load).toHaveBeenCalledTimes(index);
        await vi.advanceTimersByTimeAsync(1);
        expect(load).toHaveBeenCalledTimes(index + 1);
      }
    } finally {
      vi.useRealTimers();
    }
  });
});

it("retries a failed gap snapshot without opening another connection", async () => {
  vi.useFakeTimers();
  try {
    const source = new Source();
    const connect = vi.fn(() => source);
    const load = vi.fn().mockRejectedValueOnce(new Error("unavailable")).mockResolvedValue(snap(3));
    const stream = createEventStream({ origin: "http://localhost", eventSource: connect, snapshot: load });
    const unsubscribe = stream.subscribe("p", 1, { onChange: () => {} });
    source.emit("change", {}, "3");
    await vi.advanceTimersByTimeAsync(1000);
    expect(stream.isLocked("p")).toBe(true);
    await vi.advanceTimersByTimeAsync(2000);
    expect(load).toHaveBeenCalledTimes(2);
    expect(stream.isLocked("p")).toBe(false);
    expect(connect).toHaveBeenCalledOnce();
    unsubscribe();
    expect(vi.getTimerCount()).toBe(0);
  } finally {
    vi.useRealTimers();
  }
});

it("asks again when an answer from before a resync is older than what is shown", async () => {
  const sources: Source[] = [];
  const answers: ((value: StudioSnapshot) => void)[] = [];
  const shown: number[] = [];
  const stream = createEventStream({
    origin: "http://localhost",
    eventSource: () => {
      sources.push(new Source());
      return sources.at(-1)!;
    },
    snapshot: () => new Promise((resolve) => answers.push(resolve)),
  });
  const stop = stream.subscribe("p", 5, { onChange: (value) => shown.push(value.streamSeq) });
  sources[0].emit("change", { attempt_id: "old", generation: 1 }, "6");
  stream.noteSnapshot("p", snap(8));
  sources[0].emit("resync", { reason: "cursor_expired" });
  answers[0](snap(6));
  await vi.waitFor(() => expect(answers).toHaveLength(2));
  expect(shown).toEqual([]);
  answers[1](snap(9));
  await vi.waitFor(() => expect(sources).toHaveLength(2));
  expect(shown).toEqual([9]);
  stop();
});

it("takes only state from the server when an event of an old attempt arrives late", async () => {
  const source = new Source();
  const running = { streamSeq: 9, attempts: [{ data: { attempt_id: "new", generation: 2 } }] };
  const change = vi.fn();
  const stream = createEventStream({
    origin: "http://localhost",
    eventSource: () => source,
    snapshot: async () => running as unknown as StudioSnapshot,
  });
  const stop = stream.subscribe("p", 8, { onChange: change });
  const late = { type: "attempt.output_rejected", attempt_id: "old", generation: 1 };
  source.emit("change", late, "9");
  await vi.waitFor(() => expect(change).toHaveBeenCalledOnce());
  source.emit("change", late, "7");
  await Promise.resolve();
  expect(change.mock.calls).toEqual([[running]]);
  stop();
});

it("gets every event once when it reconnects while events are being written", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  try {
    // Máy chủ giả giữ sổ event; mỗi kết nối phát lại từ số client đã nhận rồi nhận event mới.
    let written = 0;
    const opened: number[] = [];
    const received: number[] = [];
    const sources: Source[] = [];
    const send = (source: Source, seq: number) => {
      received.push(seq);
      source.emit("change", {}, String(seq));
    };
    const write = (count: number, deliver: boolean) => {
      for (let i = 0; i < count; i++) {
        written += 1;
        if (deliver) send(sources.at(-1)!, written);
      }
    };
    const shown: number[] = [];
    const stream = createEventStream({
      origin: "http://localhost",
      eventSource: (url) => {
        const after = Number(new URL(url).searchParams.get("after"));
        opened.push(after);
        const source = new Source();
        sources.push(source);
        // Event ghi giữa lúc client tải snapshot và lúc kết nối mở: máy chủ phát lại.
        if (sources.length > 1) written += 2;
        void Promise.resolve().then(() => {
          for (let seq = after + 1; seq <= written; seq++) send(source, seq);
        });
        return source;
      },
      // Snapshot chụp ngay trước các event chưa tới: phần còn lại chỉ có thể đến từ kết nối mới.
      snapshot: async () => snap(received.length ? Math.max(...received) : 0),
    });
    const stale = vi.fn();
    const stop = stream.subscribe("p", 0, {
      onChange: (value) => shown.push(value.streamSeq),
      onStale: stale,
    });
    for (let round = 0; round < 4; round++) {
      await vi.advanceTimersByTimeAsync(0);
      write(3, true);
      write(2, false); // đã ghi nhưng kết nối đứt trước khi tới client
      const source = sources.at(-1)!;
      source.readyState = 2;
      source.onerror!();
      await vi.advanceTimersByTimeAsync(30000);
      expect(sources).toHaveLength(round + 2);
    }
    await vi.waitFor(() => expect(shown.at(-1)).toBe(written));
    expect(written).toBe(28);
    expect(received).toEqual(Array.from({ length: written }, (_, index) => index + 1));
    expect(opened).toEqual([0, 3, 10, 17, 24]);
    expect(shown).toEqual([...shown].sort((a, b) => a - b));
    expect(stream.isLocked("p")).toBe(false);
    stop();
  } finally {
    vi.useRealTimers();
  }
});
