import type { SkillsClient } from "../skills";
import { apiError } from "./errors";
import type { Transport } from "./agent-drafts-client";
export function skillsApi({ request }: Pick<Transport, "request">): SkillsClient {
  return {
    async skills(projectId) {
      const query = projectId === null ? "" : `?${new URLSearchParams({ projectId })}`;
      const response = await request(`/api/v1/skills${query}`);
      if (response.status === 403) return { kind: "not_allowed" };
      if (response.status === 404) return { kind: "not_found" };
      if (!response.ok) throw apiError("response_lost");
      return { kind: "done", value: await response.json() };
    },
  };
}
