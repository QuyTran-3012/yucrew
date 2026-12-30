import type { AgentManagementClient } from "../agent-management";
import { apiError, jsonObject, stringField } from "./errors";
type Transport = { request(path: string): Promise<Response>; json(response: Response): Promise<unknown> };
export function agentManagementApi({ request, json }: Transport): AgentManagementClient {
  async function read<T>(path: string): Promise<{ value: T; etag: string | null }> {
    const response = await request(path);
    const body = await json(response);
    if (!response.ok)
      throw apiError(
        response.status === 404 ? "missing" : (stringField(jsonObject(body), "code") ?? "response_lost"),
      );
    return { value: body as T, etag: response.headers.get("ETag") };
  }
  return {
    fleet: async (projectId) =>
      (
        await read<Awaited<ReturnType<AgentManagementClient["fleet"]>>>(
          `/api/v1/fleet${projectId === undefined ? "" : `?projectId=${encodeURIComponent(projectId)}`}`,
        )
      ).value,
    systemHealth: async () =>
      (await read<Awaited<ReturnType<AgentManagementClient["systemHealth"]>>>("/api/v1/system-health")).value,
    agentRegistry: () => read("/api/v1/agent-registry"),
  };
}
