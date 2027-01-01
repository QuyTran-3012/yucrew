import { spawn, type ChildProcess } from "node:child_process";
import { request, type IncomingMessage } from "node:http";
import { createServer } from "node:net";
import { Readable } from "node:stream";
import { once } from "node:events";
import { afterEach } from "vitest";
import { createApiClient } from "./api-client";
import type { EventSourceLike } from "./event-stream";
import type { ClientHarness } from "../studio-client.contract.test";

export function createTestServer() {
  let child: ChildProcess;
  let port = 0;
  let origin = "";
  let cookie = "";
  let csrf = "";
  let control = Promise.resolve();
  const streams = new Set<EventSourceLike>();
  const gaps = new Set<() => void>();
  const cuts = new Map<EventSourceLike, (closed: boolean) => void>();
  const received: number[] = [];
  const openedAfter: number[] = [];
  let endedCount = 0;
  let endedResolve: ((count: number) => void) | undefined;
  const raw = (path: string, init: RequestInit = {}): Promise<IncomingMessage> =>
    new Promise((resolve, reject) => {
      const headers = new Headers(init.headers);
      headers.set("host", `127.0.0.1:${port}`);
      headers.set("origin", origin);
      if (cookie) headers.set("cookie", cookie);
      const req = request(
        { host: "127.0.0.1", port, path, method: init.method ?? "GET", headers: Object.fromEntries(headers) },
        resolve,
      );
      req.on("error", reject);
      if (typeof init.body === "string") req.write(init.body);
      req.end();
    });
  const fetcher: typeof fetch = async (input, init = {}) => {
    await control;
    const response = await raw(
      new URL(String(input), origin).pathname + new URL(String(input), origin).search,
      init,
    );
    const setCookie = response.headers["set-cookie"]?.[0];
    if (setCookie) cookie = setCookie.split(";")[0];
    const headers = new Headers();
    for (const [key, value] of Object.entries(response.headers))
      if (value) headers.set(key, Array.isArray(value) ? value.join(", ") : value);
    return new Response(response.statusCode === 204 ? null : (Readable.toWeb(response) as ReadableStream), {
      status: response.statusCode,
      headers,
    });
  };
  function eventSource(url: string): EventSourceLike {
    let closed = false;
    let last = "";
    let response: IncomingMessage | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const listeners = new Map<string, Set<(event: MessageEvent<string>) => void>>();
    const source: EventSourceLike = {
      readyState: 0,
      onopen: null,
      onerror: null,
      close() {
        closed = true;
        response?.destroy();
        if (retry) clearTimeout(retry);
        Object.assign(source, { readyState: 2 });
        streams.delete(source);
        cuts.delete(source);
      },
      addEventListener(type, listener) {
        if (!listeners.has(type)) listeners.set(type, new Set());
        listeners.get(type)!.add(listener);
      },
      removeEventListener(type, listener) {
        listeners.get(type)?.delete(listener);
      },
    };
    streams.add(source);
    openedAfter.push(Number(new URL(url).searchParams.get("after")));
    cuts.set(source, (final) => {
      if (final) closed = true;
      response?.destroy();
      if (!final) return;
      Object.assign(source, { readyState: 2 });
      source.onerror?.();
    });
    const connect = async () => {
      try {
        const u = new URL(url);
        response = await raw(u.pathname + u.search, { headers: last ? { "Last-Event-ID": last } : {} });
        if (closed) {
          response.destroy();
          return;
        }
        if (response.statusCode !== 200) {
          // Như trình duyệt: mã khác 200 thì đóng hẳn, không tự nối lại.
          response.destroy();
          Object.assign(source, { readyState: 2 });
          source.onerror?.();
          return;
        }
        Object.assign(source, { readyState: 1 });
        source.onopen?.();
        let buffer = "";
        for await (const chunk of response) {
          buffer += String(chunk).replace(/\r\n/g, "\n");
          let end: number;
          while ((end = buffer.indexOf("\n\n")) >= 0) {
            const block = buffer.slice(0, end);
            buffer = buffer.slice(end + 2);
            let type = "message";
            const data: string[] = [];
            for (const line of block.split("\n")) {
              const [field, ...rest] = line.split(":");
              const value = rest.join(":").replace(/^ /, "");
              if (field === "event") type = value;
              if (field === "id") last = value;
              if (field === "data") data.push(value);
            }
            if (data.length && type === "change") received.push(Number(last));
            if (data.length)
              for (const listener of listeners.get(type) ?? [])
                listener(new MessageEvent(type, { data: data.join("\n"), lastEventId: last }));
          }
        }
        if (!closed) throw new Error("stream_closed");
      } catch {
        if (!closed) {
          Object.assign(source, { readyState: 0 });
          source.onerror?.();
          retry = setTimeout(() => void connect(), 1000);
        }
      }
    };
    void connect();
    return source;
  }
  const fault = async (kind: string, projectId?: string) => {
    const response = await raw("/__test__/fault", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ kind, projectId }),
    });
    response.resume();
    await once(response, "end");
    if (response.statusCode !== 200) throw new Error("fault_failed");
  };
  afterEach(() => {
    for (const stream of streams) stream.close();
    gaps.clear();
  });
  return {
    async start() {
      const socket = createServer();
      socket.listen(0, "127.0.0.1");
      await once(socket, "listening");
      port = (socket.address() as { port: number }).port;
      await new Promise<void>((resolve, reject) =>
        socket.close((error) => (error ? reject(error) : resolve())),
      );
      origin = `https://127.0.0.1:${port}`;
      child = spawn(
        "uv",
        ["run", "--project", "backend", "python", "-m", "aegisflow.testing.server", "--port", String(port)],
        {
          cwd: "..",
          env: {
            YUCREW_TEST_DATABASE_URL: "postgresql+psycopg://aegisflow@127.0.0.1:5436/aegisflow_test",
            UV_CACHE_DIR: ".uv-cache",
            ...process.env,
          },
          stdio: ["ignore", "ignore", "inherit"],
        },
      );
      const deadline = Date.now() + 60000;
      while (Date.now() < deadline) {
        if (child.exitCode !== null) throw new Error("test_server_exited");
        try {
          const response = await raw("/healthz");
          response.resume();
          if (response.statusCode === 200) return;
        } catch {
          /* Chờ máy chủ. */
        }
        await new Promise((resolve) => setTimeout(resolve, 50));
      }
      throw new Error("test_server_timeout");
    },
    async stop() {
      if (child && child.exitCode === null) {
        child.kill("SIGTERM");
        await once(child, "exit");
      }
    },
    async harness(): Promise<ClientHarness> {
      cookie = "";
      csrf = "";
      endedCount = 0;
      received.length = openedAfter.length = 0;
      control = Promise.resolve();
      const reset = await fetcher(`${origin}/__test__/reset`, { method: "POST" });
      const data = (await reset.json()) as { password: string; projectId: string; foreignProjectId: string };
      const login = await fetcher(`${origin}/api/v1/session`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ password: data.password }),
      });
      if (!login.ok) throw new Error("login_failed");
      csrf = ((await login.json()) as { csrfToken: string }).csrfToken;
      const makeClient = () => {
        const client = createApiClient({
          origin,
          fetch: fetcher,
          eventSource,
          online: () => true,
          onSessionEnded: () => {
            endedCount++;
            endedResolve?.(endedCount);
          },
        });
        const subscribe = client.subscribe;
        client.subscribe = (project, after, change, stale) =>
          subscribe(project, after, change, () => {
            stale?.();
            for (const resolve of gaps) resolve();
            gaps.clear();
          });
        return client;
      };
      return {
        client: makeClient(),
        async nonOwner() {
          const script = `
from sqlalchemy import update
from aegisflow.db.engine import make_engine
from aegisflow.db import tables as t
import os
engine = make_engine(os.environ["YUCREW_TEST_DATABASE_URL"])
with engine.begin() as conn:
    conn.execute(update(t.actor).where(t.actor.c.kind == "owner").values(kind="manager"))
engine.dispose()
`;
          const process = spawn("uv", ["run", "--project", "backend", "python", "-c", script], {
            cwd: "..",
            env: globalThis.process.env,
            stdio: "ignore",
          });
          const [status] = await once(process, "exit");
          if (status !== 0) throw new Error("nonowner_setup_failed");
          return makeClient();
        },
        async prepareLibrary() {
          const script = `
from pathlib import Path
from tempfile import TemporaryDirectory
from sqlalchemy import select
from aegisflow.context import agent_versions
from aegisflow.context.agent_bundle import Bundle
from aegisflow.contracts.library import LibraryPolicy
from aegisflow.db import tables as t
from aegisflow.db.engine import make_engine
from aegisflow.evaluation import pointer
from aegisflow.library import lifecycle
from tests.k22.library_support import copy_unproven
import os
root = Path.cwd()
engine = make_engine(os.environ["YUCREW_TEST_DATABASE_URL"])
installed = lifecycle.prepare(root / "library")
with TemporaryDirectory(prefix=".library-contract-", dir=root) as tmp:
    copy_unproven(root / "library", Path(tmp) / "library")
    unproven = lifecycle.prepare(Path(tmp) / "library")
with engine.connect() as conn:
    actor = conn.scalar(select(t.actor.c.id).where(t.actor.c.kind == "owner"))
    base = Bundle.model_validate(conn.scalar(select(t.agent_snapshot.c.content).limit(1)))
bundle = agent_versions.with_library(base, installed.files, LibraryPolicy(library_digest=installed.digest, stages=()))
with engine.begin() as conn:
    lifecycle.import_release(conn, installed, actor)
    lifecycle.import_release(conn, unproven, actor)
    agent_versions.save(conn, bundle, "installed", base.version, validated=True)
    pointer.append(conn, after=0, action="activate", subject_version=bundle.version, snapshot_version=bundle.version, subject=bundle.subject.model_dump(mode="json"), unevaluated=False, share_confirmation=None, profile="contract", receipt_ids=[], run_ids=[], reason="contract test", actor_id=actor, command_key="library-setup")
engine.dispose()
`;
          const process = spawn("uv", ["run", "--project", "backend", "python", "-c", script], {
            cwd: "..",
            env: globalThis.process.env,
            stdio: "ignore",
          });
          const [status] = await once(process, "exit");
          if (status !== 0) throw new Error("library_setup_failed");
        },
        projectId: data.projectId,
        foreignProjectId: data.foreignProjectId,
        secondTab: makeClient,
        dropNextResponse() {
          control = control.then(() => fault("drop"));
        },
        holdPending() {
          control = control.then(() => fault("pending"));
        },
        async createStreamGap() {
          const seen = streams.size ? new Promise<void>((resolve) => gaps.add(resolve)) : Promise.resolve();
          await fault("gap", data.projectId);
          await seen;
        },
      };
    },
    /** Số thứ tự mọi event đã tới client, qua tất cả các kết nối. */
    received,
    openedAfter,
    /** Cắt kết nối: trình duyệt tự nối lại, hoặc (final) bỏ hẳn để client mở kết nối mới. */
    cutStreams(final: boolean) {
      for (const cut of [...cuts.values()]) cut(final);
    },
    writeReversed(projectId: string) {
      return fault("reversed", projectId);
    },
    endedCount() {
      return endedCount;
    },
    sessionEnded() {
      return new Promise<number>((resolve) => {
        endedResolve = resolve;
      });
    },
    async logout() {
      const response = await fetcher(`${origin}/api/v1/session`, {
        method: "DELETE",
        headers: { "X-CSRF-Token": csrf },
      });
      if (!response.ok) throw new Error("logout_failed");
    },
  };
}
