import type { AccountsClient, AccountResult } from "../accounts";
import { apiError, jsonObject, stringField } from "./errors";
export type Transport = {
  request(path: string, init?: RequestInit): Promise<Response>;
  json(response: Response): Promise<unknown>;
  token(): Promise<string>;
  forgetToken(): void;
  online(): boolean;
};
const base = "/api/v1/accounts";
const enc = encodeURIComponent;
/** Đọc và ghi theo kiểu lệnh chung: tài khoản và phân công cùng dùng. */
export function commandApi({ request, json, token, forgetToken, online }: Transport) {
  async function readResponse(path: string): Promise<{ body: unknown; response: Response }> {
    const response = await request(path);
    const body = await json(response);
    if (!response.ok)
      throw apiError(
        response.status === 404 ? "missing" : (stringField(jsonObject(body), "code") ?? "response_lost"),
      );
    return { body, response };
  }
  async function read<T>(path: string): Promise<T> {
    return (await readResponse(path)).body as T;
  }
  async function readWithEtag<T>(path: string): Promise<T & { etag: string }> {
    const { body, response } = await readResponse(path);
    const etag = response.headers.get("ETag");
    if (!etag) throw apiError("response_lost");
    return { ...(body as T), etag };
  }
  async function post<T>(path: string, body: unknown, key: string, etag?: string): Promise<AccountResult<T>> {
    if (!online()) return { kind: "refused", code: "offline" };
    const response = await request(path, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Idempotency-Key": key,
        "X-CSRF-Token": await token(),
        ...(etag === undefined ? {} : { "If-Match": etag }),
      },
      body: JSON.stringify(body),
    });
    const payload = jsonObject(await json(response));
    const kind = stringField(payload, "kind");
    const code = stringField(payload, "code");
    if (response.status === 404) return { kind: "refused", code: "missing" };
    if (kind === "recorded") return { kind, value: payload?.value as T };
    if (kind === "pending") return { kind };
    if (
      kind === "stale" ||
      kind === "precondition_required" ||
      code === "stale_revision" ||
      code === "stale_digest"
    )
      return { kind: "stale" };
    if (code === "invalid_csrf") {
      forgetToken();
      throw apiError("response_lost");
    }
    if (kind === "blocked")
      return {
        kind: "refused",
        code:
          Array.isArray(payload?.reasons) && typeof payload.reasons[0] === "string"
            ? payload.reasons[0]
            : "missing",
      };
    if (code) return { kind: "refused", code };
    throw apiError("response_lost");
  }
  return { read, readWithEtag, post };
}

export function accountsApi(transport: Transport): AccountsClient {
  const { read, post } = commandApi(transport);
  return {
    accounts: () => read(base),
    accountDraft: (id) => read(`${base}/drafts/${enc(id)}`),
    createAccountDraft: (input, key) => post(`${base}/drafts`, input, key),
    saveAccountDraft: ({ id, ...body }, key) => post(`${base}/drafts/${enc(id)}/save`, body, key),
    cancelAccountDraft: ({ id, ...body }, key) => post(`${base}/drafts/${enc(id)}/cancel`, body, key),
    orderAccounts: (input, key) => post(`${base}/order`, input, key),
    refreshModels: ({ id, etag, ...body }, key) => post(`${base}/${enc(id)}/models`, body, key, etag),
    allowModel: ({ id, etag, ...body }, key) => post(`${base}/${enc(id)}/models/allow`, body, key, etag),
    setAccountParallel: ({ id, etag, ...body }, key) => post(`${base}/${enc(id)}/parallel`, body, key, etag),
    setAccountEnabled: ({ id, etag, ...body }, key) => post(`${base}/${enc(id)}/enabled`, body, key, etag),
    setAutoSwitch: ({ cli, etag, ...body }, key) => post(`${base}/cli/${enc(cli)}`, body, key, etag),
    removeAccount: ({ id, etag, ...body }, key) => post(`${base}/${enc(id)}/remove`, body, key, etag),
    currentSignin: () => read(`${base}/signin/current`),
    signin: (id) => read(`${base}/signin/${enc(id)}`),
    startSignin: (input, key) => post(`${base}/signin`, input, key),
    sendSigninCode: ({ id, etag, ...body }, key) => post(`${base}/signin/${enc(id)}/code`, body, key, etag),
    cancelSignin: ({ id, etag, ...body }, key) => post(`${base}/signin/${enc(id)}/cancel`, body, key, etag),
    tryNow: ({ projectId, requestId }, key) =>
      post(`/api/v1/projects/${enc(projectId)}/requests/${enc(requestId)}/try-now`, {}, key),
  };
}
