import type { AgentActivationClient } from "../agent-management";
import { apiError } from "./errors";
import { draftWriter, type Transport } from "./agent-drafts-client";

export function agentActivationApi(transport: Transport): AgentActivationClient {
  const write = draftWriter(transport);
  return {
    activateDraft: ({ id, etag, key, ...body }) =>
      write(`/api/v1/agent-drafts/${encodeURIComponent(id)}/activate`, key, body, etag),
    useInstalled: ({ etag, key, ...body }) => write("/api/v1/agent-registry/use-installed", key, body, etag),
    rollbackAgents: ({ etag, key, ...body }) => write("/api/v1/agent-registry/rollback", key, body, etag),
    async agentHistory(cursor) {
      const response = await transport.request(
        `/api/v1/agent-registry/history${cursor ? `?${new URLSearchParams({ cursor })}` : ""}`,
      );
      if (!response.ok) throw apiError(response.status === 404 ? "not_found" : "response_lost");
      return {
        value: (await transport.json(response)) as Awaited<
          ReturnType<AgentActivationClient["agentHistory"]>
        >["value"],
        etag: response.headers.get("ETag"),
      };
    },
  };
}
