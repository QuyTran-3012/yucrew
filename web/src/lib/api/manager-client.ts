import type { ManagerClient } from "../manager-work";
import type { Transport } from "./agent-drafts-client";
import { apiError, jsonObject } from "./errors";

const enc = encodeURIComponent;
const path = (projectId: string, requestId: string) =>
  `/api/v1/projects/${enc(projectId)}/requests/${enc(requestId)}/manager`;
export function managerApi({ request, json, token }: Transport): ManagerClient {
  async function read<T>(url: string): Promise<T | null> {
    const response = await request(url);
    if (response.status === 404) return null;
    if (!response.ok) throw apiError("response_lost");
    return (await json(response)) as T;
  }
  return {
    managerWork: ({ projectId, requestId }) => read(path(projectId, requestId)),
    managerQuestions: () => read("/api/v1/manager/questions"),
    async answerManagerQuestion({ projectId, requestId, etag, ...body }, key) {
      try {
        const response = await request(`${path(projectId, requestId)}/answer`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "Idempotency-Key": key,
            "If-Match": etag,
            "X-CSRF-Token": await token(),
          },
          body: JSON.stringify(body),
        });
        if (response.status === 412) return { kind: "stale" };
        if (response.status === 404) return { kind: "refused", code: "missing" };
        const data = jsonObject(await json(response));
        if (response.ok && typeof data?.revision === "number")
          return { kind: "recorded", value: { revision: data.revision } };
        if (response.ok && data?.kind === "recorded") {
          const value = jsonObject(data.value);
          if (typeof value?.revision === "number")
            return { kind: "recorded", value: { revision: value.revision } };
        }
        if (
          data?.kind === "stale" ||
          data?.kind === "precondition_required" ||
          data?.code === "stale_revision"
        )
          return { kind: "stale" };
        if (!response.ok && response.status >= 400 && response.status < 500 && typeof data?.code === "string")
          return { kind: "refused", code: data.code };
        throw apiError("response_lost");
      } catch {
        throw apiError("response_lost");
      }
    },
  };
}
