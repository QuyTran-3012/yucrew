import type { components } from "@/generated/api";

type Schema = components["schemas"];
export type SkillKind = Schema["SkillSearchCandidate"]["kind"];
export type SearchState = Schema["SkillSearchView"]["state"];
export type Candidate = Schema["SkillSearchCandidate"];
export type Finding = Schema["SkillSearchFinding"];
export type Condition = Schema["SkillSearchCondition"];
export type Ticket = Schema["SkillSearchTicket"];
export type SearchInput = Schema["SkillSearchLink"] | Schema["SkillSearchNeed"];
export type SkillSearch = Schema["SkillSearchView"];
export type Target = Schema["SkillSearchPreview"]["target"];
export type Preview = Schema["SkillImportPreview"];
export type AddResult =
  | Schema["SkillSearchAdded"]
  | Schema["SkillSearchDraft"]
  | Schema["SkillSearchPullRequests"]
  | Schema["SkillSearchProposal"];
export type Selection = Schema["SkillSearchPreview"];
export interface SkillAddClient {
  skillSearches(): Promise<
    { kind: "done"; items: SkillSearch[] } | { kind: "not_supported" | "not_allowed" }
  >;
  createSkillSearch(input: SearchInput, key: string): Promise<{ searchId: string }>;
  skillSearch(id: string): Promise<SkillSearch>;
  readSkillSearch(id: string, candidateId: string, etag: string, key: string): Promise<void>;
  communitySkillSearch(id: string, etag: string, key: string): Promise<void>;
  cancelCommunitySkillSearch(id: string, etag: string, key: string): Promise<void>;
  cancelSkillSearch(id: string, etag: string, key: string): Promise<void>;
  previewSkillSearch(id: string, selection: Selection): Promise<Preview>;
  addSkillSearch(
    id: string,
    selection: Selection & { asDraft: boolean },
    etag: string,
    key: string,
  ): Promise<AddResult>;
  skillFolders(projectId: string): Promise<{ folders: { path: string; label: string }[] }>;
}
