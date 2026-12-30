import type { LibraryClient, LibraryRead, LibraryResult, LibraryUnavailableCode } from "../library";
import type { OutsideChange, OutsidePackagesView } from "../library-outside";
import { apiError, jsonObject, stringField } from "./errors";
import type { Transport } from "./agent-drafts-client";
import type { components } from "../../generated/api";

type Schema = components["schemas"];

const unavailableCodes: readonly string[] = [
  "library_unavailable",
  "read_error",
  "symlink",
  "file_type",
  "limit",
  "invalid_utf8",
  "cr_bytes",
  "secret",
  "digest_mismatch",
  "invalid",
  "missing",
  "unknown_file",
  "path_missing",
  "duplicate_id",
  "id_folder",
  "requires",
  "source_missing",
  "receipt_missing",
  "receipt_changed",
  "receipt_invalid",
  "receipt_failed",
  "receipt_stale",
  "library_revoked",
  "unknown_stack",
  "cases_not_proven",
  "not_verified",
  "stale",
] satisfies readonly LibraryUnavailableCode[];
const enc = encodeURIComponent;
type LibraryTransport = Omit<Transport, "request"> & {
  request(path: string, init?: RequestInit, allowServiceUnavailable?: boolean): Promise<Response>;
};
export function libraryApi({ request, token }: LibraryTransport): LibraryClient {
  async function failure(response: Response) {
    if (response.status === 403) return { kind: "not_allowed" } as const;
    if (response.status === 404) return { kind: "not_found" } as const;
    const body = jsonObject(await response.json());
    const code = stringField(body, "code");
    if (response.status === 503 && code && unavailableCodes.includes(code))
      return { kind: "unavailable", code: code as LibraryUnavailableCode } as const;
    return null;
  }
  async function read<T>(path: string): Promise<LibraryRead<{ value: T; etag: string | null }>> {
    const response = await request(path, {}, true);
    if (!response.ok) {
      const result = await failure(response);
      if (result) return result;
      throw apiError("response_lost");
    }
    const value: T = await response.json();
    return { kind: "done", value: { value, etag: response.headers.get("ETag") } };
  }
  async function plain<T>(path: string): Promise<LibraryRead<T>> {
    const result = await read<T>(path);
    return result.kind === "done" ? { kind: "done", value: result.value.value } : result;
  }
  async function write<T>(
    path: string,
    key: string,
    body: object,
    etag?: string,
    current?: () => Promise<LibraryRead<number>>,
  ): Promise<LibraryResult<T>> {
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      "Idempotency-Key": key,
      "X-CSRF-Token": await token(),
    };
    if (etag !== undefined) headers["If-Match"] = etag;
    const response = await request(path, { method: "POST", headers, body: JSON.stringify(body) }, true);
    if (response.ok) {
      const recorded: { kind: "recorded"; value: T } = await response.json();
      if (recorded.kind !== "recorded") throw apiError("response_lost");
      return { kind: "done", value: recorded.value };
    }
    if ([403, 404, 503].includes(response.status)) {
      const result = await failure(response);
      if (result) return result;
      throw apiError("response_lost");
    }
    const data = jsonObject(await response.json());
    const code = stringField(data, "code");
    if (data?.kind === "precondition_required") {
      if (!current) throw apiError("response_lost");
      const result = await current();
      return result.kind === "done" ? { kind: "stale", currentRevision: result.value } : result;
    }
    if (data?.kind === "stale" || code === "stale") {
      const revision = data?.kind === "stale" ? data.current_revision : data?.revision;
      if (revision !== null && typeof revision !== "number") throw apiError("response_lost");
      return { kind: "stale", currentRevision: revision };
    }
    switch (code) {
      case "library_changed":
      case "idempotency_conflict":
      case "revoked":
      case "library_missing":
      case "invalid_request":
      case "invalid_idempotency_key":
        return { kind: "refused", code };
      case "not_verified":
      case "library_revoked":
        if (!Array.isArray(data?.ids) || !data.ids.every((id: unknown) => typeof id === "string"))
          throw apiError("response_lost");
        return { kind: "refused", code, ids: data.ids };
      case "unknown_stack":
      case "unsupported_version":
      case "invalid": {
        const folder = data?.folder;
        if (folder !== undefined && folder !== null && typeof folder !== "string")
          throw apiError("response_lost");
        return { kind: "refused", code, folder: folder ?? null };
      }
      default:
        throw apiError("response_lost");
    }
  }
  const outside = "/api/v1/library/outside";
  const changeOutside = (action: string, { key, etag, ...body }: OutsideChange) =>
    write<{ revision: number }>(`${outside}/${action}`, key, body, etag, async () => {
      const result = await plain<OutsidePackagesView>(outside);
      if (result.kind !== "done") return result;
      const found = result.value.packages.find((p) => p.ecosystem === body.ecosystem && p.name === body.name);
      return found ? { kind: "done", value: found.revision } : { kind: "not_found" };
    });
  return {
    libraryOutside: () => plain(outside),
    libraryOutsideSetAside: (input) => changeOutside("set-aside", input),
    libraryOutsideBringBack: (input) => changeOutside("bring-back", input),
    libraryUsage: () => plain("/api/v1/library/usage"),
    libraryReleases: (cursor) =>
      plain(`/api/v1/library/releases${cursor ? `?${new URLSearchParams({ cursor })}` : ""}`),
    libraryRelease: (digest) => read(`/api/v1/library/releases/${enc(digest)}`),
    libraryExport: (digest) => plain(`/api/v1/library/releases/${enc(digest)}/export`),
    libraryPolicy: () => plain("/api/v1/library/policy"),
    libraryInstalled: () => plain("/api/v1/library/installed"),
    projectLibrary: (projectId) => read(`/api/v1/projects/${enc(projectId)}/library`),
    libraryImport: ({ key, ...body }) => write("/api/v1/library/import", key, body),
    libraryApprove: ({ digest, key, etag, revision }) =>
      write(`/api/v1/library/releases/${enc(digest)}/approve`, key, { revision }, etag, async () => {
        const result = await read<Schema["ReleaseDetail"]>(`/api/v1/library/releases/${enc(digest)}`);
        return result.kind === "done" ? { kind: "done", value: result.value.value.revision } : result;
      }),
    libraryWithdraw: ({ key, ...body }) => write("/api/v1/library/revoke", key, body),
    libraryConfirm: ({ projectId, key, etag, ...body }) =>
      write(`/api/v1/projects/${enc(projectId)}/library`, key, body, etag, async () => {
        const result = await read<Schema["BindingView"]>(`/api/v1/projects/${enc(projectId)}/library`);
        return result.kind === "done"
          ? { kind: "done", value: result.value.value.binding?.revision ?? 0 }
          : result;
      }),
  };
}
