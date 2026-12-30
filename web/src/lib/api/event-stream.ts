import type { StudioSnapshot } from "../studio-client";
import { isApiError } from "./errors";

export type EventSourceLike = {
  readonly readyState: number;
  close(): void;
  onopen: (() => void) | null;
  onerror: (() => void) | null;
  addEventListener?(type: string, listener: (event: MessageEvent<string>) => void): void;
  removeEventListener?(type: string, listener: (event: MessageEvent<string>) => void): void;
};
type Subscriber = { onChange: (snapshot: StudioSnapshot) => void; onStale?: () => void };
type ProjectState = {
  last: number;
  seen: number;
  delivered: number;
  resets: number;
  shown: number;
  source: EventSourceLike | null;
  subscribers: Set<Subscriber>;
  refreshing: Promise<boolean> | null;
  refreshAgain: boolean;
  locked: boolean;
  gap: boolean;
  timers: ReturnType<typeof setTimeout>[];
  reconnectIndex: number;
  retryTimer: ReturnType<typeof setTimeout> | null;
  connectingLost: boolean;
};
type Options = {
  origin: string;
  eventSource: (url: string) => EventSourceLike;
  snapshot(projectId: string): Promise<StudioSnapshot>;
  onSessionEnded?: () => void;
};

export function createEventStream(options: Options) {
  const projects = new Map<string, ProjectState>();
  let sessionEnded = false;
  const endSession = () => {
    if (!sessionEnded) {
      sessionEnded = true;
      for (const state of projects.values()) close(state);
      options.onSessionEnded?.();
    }
  };
  const stale = (state: ProjectState) => {
    for (const subscriber of state.subscribers) {
      try {
        subscriber.onStale?.();
      } catch {
        /* Một subscriber lỗi không ảnh hưởng subscriber khác. */
      }
    }
  };
  const get = (projectId: string): ProjectState => {
    let state = projects.get(projectId);
    if (!state) {
      state = {
        last: -1,
        seen: -1,
        delivered: -1,
        resets: 0,
        shown: -1,
        source: null,
        subscribers: new Set(),
        refreshing: null,
        refreshAgain: false,
        locked: false,
        gap: false,
        timers: [],
        reconnectIndex: 0,
        retryTimer: null,
        connectingLost: false,
      };
      projects.set(projectId, state);
    }
    return state;
  };
  const close = (state: ProjectState) => {
    state.source?.close();
    state.source = null;
    state.timers.splice(0).forEach(clearTimeout);
    if (state.retryTimer) clearTimeout(state.retryTimer);
    state.retryTimer = null;
  };
  const applySnapshot = (state: ProjectState, snapshot: StudioSnapshot) => {
    if (snapshot.streamSeq < state.delivered) return false;
    state.delivered = snapshot.streamSeq;
    state.last = Math.max(state.last, snapshot.streamSeq);
    state.seen = Math.max(state.seen, snapshot.streamSeq);
    if (snapshot.streamSeq >= state.seen && !state.gap) {
      state.locked = false;
      if (state.retryTimer) clearTimeout(state.retryTimer);
      state.retryTimer = null;
    }
    return true;
  };
  const retrySnapshot = (projectId: string, state: ProjectState) => {
    if (!state.locked || !state.source || !state.subscribers.size || sessionEnded || state.retryTimer) return;
    const waits = [1000, 2000, 5000, 10000, 30000];
    const wait = waits[Math.min(state.reconnectIndex++, waits.length - 1)];
    state.retryTimer = setTimeout(() => {
      state.retryTimer = null;
      state.gap = false;
      void refresh(projectId, state);
    }, wait);
  };
  const refresh = (projectId: string, state: ProjectState): Promise<boolean> => {
    if (state.refreshing) {
      state.refreshAgain = true;
      return state.refreshing;
    }
    const run = async () => {
      try {
        let outdated: boolean;
        do {
          state.refreshAgain = false;
          const resets = state.resets;
          const snapshot = await options.snapshot(projectId);
          if (!state.subscribers.size) return false;
          // Hỏi trước resync mà cũ hơn bản đang hiện: bỏ và hỏi lại.
          outdated = resets !== state.resets && snapshot.streamSeq < state.shown;
          if (!outdated && snapshot.streamSeq >= state.delivered) {
            applySnapshot(state, snapshot);
            for (const subscriber of state.subscribers) {
              try {
                subscriber.onChange(snapshot);
              } catch {
                /* Bỏ qua lỗi subscriber. */
              }
            }
          }
        } while (outdated || (state.refreshAgain && state.delivered < state.seen && !state.gap));
        retrySnapshot(projectId, state);
        return true;
      } catch (error) {
        stale(state);
        if (isApiError(error, "session_required")) {
          close(state);
          endSession();
        }
        retrySnapshot(projectId, state);
        return false;
      } finally {
        state.refreshing = null;
      }
    };
    state.refreshing = run();
    return state.refreshing;
  };
  const reconnect = (projectId: string, state: ProjectState) => {
    const waits = [1000, 2000, 5000, 10000, 30000];
    const wait = waits[Math.min(state.reconnectIndex++, waits.length - 1)];
    state.timers.push(
      setTimeout(async () => {
        state.gap = false;
        const ok = await refresh(projectId, state);
        if (!state.subscribers.size || sessionEnded) return;
        if (ok && !state.locked) open(projectId, state);
        else reconnect(projectId, state);
      }, wait),
    );
  };
  const open = (projectId: string, state: ProjectState) => {
    close(state);
    const source = options.eventSource(
      `${options.origin}/api/v1/projects/${encodeURIComponent(projectId)}/events?after=${state.last}`,
    );
    state.source = source;
    const message = (event: MessageEvent<string>) => {
      let value: unknown;
      try {
        value = JSON.parse(event.data);
      } catch {
        stale(state);
        return;
      }
      const payload = value as Record<string, unknown>;
      if (event.type === "change") {
        const seq = Number(event.lastEventId || payload.stream_seq);
        if (!Number.isSafeInteger(seq) || seq <= state.seen) return;
        if (seq > state.seen + 1) {
          state.locked = true;
          state.gap = true;
          state.seen = Math.max(state.seen, seq);
          stale(state);
          retrySnapshot(projectId, state);
          return;
        } else {
          state.last = seq;
          state.seen = Math.max(state.seen, seq);
        }
        if (!state.locked) void refresh(projectId, state);
      } else if (event.type === "resync") {
        // Server có thể đã được khôi phục về số nhỏ hơn: quên mọi số đã biết.
        if (state.delivered >= 0) state.shown = state.delivered;
        state.resets += 1;
        state.last = state.seen = state.delivered = -1;
        state.gap = false;
        state.locked = true;
        close(state);
        void refresh(projectId, state).then((ok) => {
          if (!state.subscribers.size || sessionEnded) return;
          if (ok && !state.locked) open(projectId, state);
          else reconnect(projectId, state);
        });
      } else if (event.type === "closed") {
        close(state);
        endSession();
      }
    };
    for (const type of ["change", "resync", "closed"]) {
      if (source.addEventListener) source.addEventListener(type, message);
    }
    source.onopen = () => {
      state.reconnectIndex = 0;
      if (state.connectingLost || state.locked) stale(state);
      state.connectingLost = false;
    };
    source.onerror = () => {
      if (source.readyState === 0) {
        if (!state.connectingLost) stale(state);
        state.connectingLost = true;
        return;
      }
      if (source.readyState !== 2) return;
      stale(state);
      close(state);
      reconnect(projectId, state);
    };
  };
  return {
    isLocked(projectId: string) {
      return get(projectId).locked;
    },
    noteSnapshot(projectId: string, snapshot: StudioSnapshot) {
      const state = get(projectId);
      if (snapshot.streamSeq < state.delivered) return;
      state.gap = false;
      applySnapshot(state, snapshot);
      if (state.locked) void refresh(projectId, state);
    },
    subscribe(projectId: string, after: number, subscriber: Subscriber) {
      const state = get(projectId);
      state.last = Math.max(state.last, after);
      state.seen = Math.max(state.seen, after);
      state.subscribers.add(subscriber);
      if (!state.source) open(projectId, state);
      return () => {
        state.subscribers.delete(subscriber);
        if (!state.subscribers.size) {
          close(state);
          projects.delete(projectId);
        }
      };
    },
  };
}
