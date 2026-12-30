import type { CommandResult, EvaluationClient, WriteKey } from "../studio-client";
import { apiError, jsonObject, stringField } from "./errors";

type Transport = {
  request(path: string, init?: RequestInit, allowServiceUnavailable?: boolean): Promise<Response>;
  json(response: Response): Promise<unknown>;
  command(
    projectId: string,
    path: string,
    input: WriteKey,
    fields: readonly string[],
  ): Promise<CommandResult<unknown>>;
};
const base = "/api/v1/evaluations";
const enc = encodeURIComponent;

export function evaluationApi({ request, json }: Transport): EvaluationClient {
  /** 503 của các đường này có mã riêng (thiếu ca, thiếu bảng phát hành), giữ lại để màn hình nói rõ. */
  async function answer(path: string): Promise<{ response: Response; body: Record<string, unknown> }> {
    const response = await request(path, {}, true);
    const body = jsonObject(await json(response));
    if (!response.ok)
      throw apiError(
        response.status === 404 ? "evaluation_unavailable" : (stringField(body, "code") ?? "response_lost"),
      );
    if (!body) throw apiError("response_lost");
    return { response, body };
  }
  async function read<T>(path: string): Promise<T> {
    return (await answer(path)).body as T;
  }
  return {
    async viewerKind() {
      const session = await read<{ actor?: { kind?: string } }>("/api/v1/session");
      return session.actor?.kind === "owner" ? "owner" : "manager";
    },
    async evaluationCases() {
      return (
        await read<{ cases: Awaited<ReturnType<EvaluationClient["evaluationCases"]>> }>(`${base}/cases`)
      ).cases;
    },
    evaluationCase(id, version, cursor) {
      const query = cursor ? `?${new URLSearchParams({ cursor })}` : "";
      return read(`${base}/cases/${enc(id)}/${enc(version)}${query}`);
    },
    evaluationComparison(left, right) {
      return read(`${base}/compare?${new URLSearchParams({ left, right })}`);
    },
    officeComparison: () => read(`${base}/office`),
    releaseView: () => read(`${base}/release`),
    async evaluationVersion(cursor) {
      const query = cursor ? `?${new URLSearchParams({ cursor })}` : "";
      const { response, body } = await answer(`${base}/version${query}`);
      return { ...body, etag: response.headers.get("ETag") ?? "" } as Awaited<
        ReturnType<EvaluationClient["evaluationVersion"]>
      >;
    },
  };
}
