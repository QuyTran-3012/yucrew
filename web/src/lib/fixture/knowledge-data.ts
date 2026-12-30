import type { KnowledgeItem } from "../studio-client";
import { digest } from "./state";

type Status = KnowledgeItem["newest"]["status"];
export type FixtureVersion = {
  id: string;
  number: number;
  revision: number;
  status: Status;
  title: string;
  tags: string[];
  body: string;
  parentId: string | null;
  holdReason: string | null;
  measured: boolean;
  createdAt: string;
};
export type FixtureSource = {
  id: string;
  projectId: string | null;
  kind: KnowledgeItem["kind"];
  stacks: string[];
  revision: number;
  revokedReason: "rights" | "outdated" | null;
  servedId: string | null;
  versions: FixtureVersion[];
  origins: {
    versionId: string;
    path: string | null;
    requestKey: string | null;
    mergeSha: string | null;
    anotherProject: boolean;
  }[];
  decisions: {
    versionId: string;
    action: "approve" | "publish" | "revoke";
    actorName: string;
    revision: number;
    digest: string;
    revokeReason: "rights" | "outdated" | null;
    acceptedUnmeasured: boolean;
    time: string;
  }[];
};

const at = "2026-12-22T09:00:00Z";
const version = (id: string, values: Partial<FixtureVersion> & { title: string; body: string }) => ({
  id,
  number: 1,
  revision: 1,
  status: "draft" as Status,
  tags: [],
  parentId: null,
  holdReason: null,
  measured: false,
  createdAt: at,
  ...values,
});
const source = (id: string, values: Partial<FixtureSource> & { versions: FixtureVersion[] }) => ({
  id,
  projectId: "fixture-workspace" as string | null,
  kind: "lesson" as FixtureSource["kind"],
  stacks: ["python"],
  revision: 1,
  revokedReason: null,
  servedId: null,
  origins: [],
  decisions: [],
  ...values,
});
const lesson = (versionId: string, requestKey: string) => ({
  versionId,
  path: null,
  requestKey,
  mergeSha: "4f2a9c1d".repeat(5),
  anotherProject: false,
});

const patchTitle = "PATCH must keep the fields it was not sent";
const patchTags = ["api", "aegis:scope-global"];
const patchBody =
  'PATCH must keep the fields it was not sent.\nExample: <img src=x onerror="alert(1)"> and **bold** stay text.\nBell \u0007 and direction \u202e marks are data.';

/** Thứ tự trong mảng là thứ tự hiện: mới nhất trước. */
export const knowledgeSeed: FixtureSource[] = [
  source("ks-conflict", {
    versions: [
      version("kv-conflict-1", {
        status: "pending",
        revision: 2,
        title: "Skip the failing test while fixing a PATCH route",
        body: "Skip the failing test while fixing a PATCH route.\nRun the suite afterwards.",
        holdReason: "rule_conflict: tests.skip AGENTS.md:12",
      }),
    ],
    origins: [lesson("kv-conflict-1", "REQ-072")],
  }),
  source("ks-patch", {
    versions: [
      version("kv-patch-1", {
        status: "approved",
        revision: 3,
        title: patchTitle,
        tags: patchTags,
        body: patchBody,
      }),
    ],
    origins: [
      lesson("kv-patch-1", "REQ-073"),
      { versionId: "kv-patch-1", path: null, requestKey: null, mergeSha: null, anotherProject: true },
    ],
    decisions: [
      {
        versionId: "kv-patch-1",
        action: "approve",
        actorName: "Owner",
        revision: 2,
        digest: digest([patchTitle, patchTags, patchBody]),
        revokeReason: null,
        acceptedUnmeasured: false,
        time: at,
      },
    ],
  }),
  source("ks-guide", {
    kind: "corpus",
    revision: 2,
    servedId: "kv-guide-1",
    versions: [
      version("kv-guide-2", {
        number: 2,
        parentId: "kv-guide-1",
        title: "Database test setup",
        body: "Start the test database first.\nUse one process per database.\nStop it when done.",
        measured: true,
      }),
      version("kv-guide-1", {
        status: "published",
        revision: 4,
        title: "Database test setup",
        body: "Start the test database first.\nStop it when done.",
      }),
    ],
    origins: [
      {
        versionId: "kv-guide-1",
        path: "corpus/db.md",
        requestKey: null,
        mergeSha: null,
        anotherProject: false,
      },
    ],
  }),
  source("ks-old", {
    revision: 3,
    revokedReason: "outdated",
    stacks: [],
    versions: [
      version("kv-old-1", {
        status: "revoked",
        revision: 5,
        title: "Old build command",
        body: "Run make build.",
      }),
    ],
  }),
  source("ks-shared", {
    projectId: null,
    kind: "corpus",
    revision: 2,
    servedId: "kv-shared-1",
    stacks: ["typescript"],
    versions: [
      version("kv-shared-1", {
        status: "published",
        revision: 4,
        title: "Keep accessible names on icon buttons",
        body: "Every icon button needs a name.",
      }),
    ],
  }),
  source("ks-promoted", {
    projectId: null,
    kind: "promoted",
    versions: [
      version("kv-promoted-1", {
        status: "pending",
        revision: 2,
        title: "Check the revision before writing",
        body: "Check the revision before writing.",
      }),
    ],
  }),
];

export const fixtureProposals = [
  {
    requestKey: "REQ-072",
    target: "AGENTS.md",
    change: "+ Keep unsent fields when handling PATCH.",
    time: at,
  },
];
