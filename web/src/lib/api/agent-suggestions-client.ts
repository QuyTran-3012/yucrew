import type { AgentSuggestionsClient } from "../agent-management";
import { apiError } from "./errors";
import { draftWriter, type Transport } from "./agent-drafts-client";

const base = "/api/v1/agent-registry/suggestions";
export function agentSuggestionsApi(transport: Transport): AgentSuggestionsClient {
  const write = draftWriter(transport);
  return {
    async agentSuggestions({ stage, cursor }) {
      const query = new URLSearchParams();
      if (stage) query.set("stage", stage);
      if (cursor) query.set("cursor", cursor);
      const response = await transport.request(`${base}${query.size ? `?${query}` : ""}`);
      if (!response.ok) throw apiError(response.status === 404 ? "not_found" : "response_lost");
      return (await transport.json(response)) as Awaited<
        ReturnType<AgentSuggestionsClient["agentSuggestions"]>
      >;
    },
    draftSuggestion: ({ id, revision, etag, key }) =>
      write(`${base}/${encodeURIComponent(id)}/draft`, key, { revision }, etag),
    dismissSuggestion: ({ id, revision, etag, key }) =>
      write(`${base}/${encodeURIComponent(id)}/dismiss`, key, { revision }, etag),
  };
}
