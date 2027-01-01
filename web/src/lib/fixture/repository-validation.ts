import { Ajv2020, type ValidateFunction } from "ajv/dist/2020.js";
import { z } from "@/lib/zod";
import bindingSchema from "@contracts/repository-binding.json";
import operationSchema from "@contracts/repository-operation.json";
import type { RepositoryBinding, RepositoryOperation, RepositoryStatus } from "@/generated/contracts";
import type { RepositoryState } from "./repository-state";
import { normalizeRepositoryUrl } from "./repository-url";
import { repositoryEtag, repositoryProfiles } from "./repository-state";
const ajv = new Ajv2020({ strict: false });
ajv.addFormat("date-time", (s: string) => Number.isFinite(Date.parse(s)));
// Biên dịch khi dùng lần đầu, vì CSP của console cấm sinh code lúc nạp trang.
function lazy(schema: object) {
  let compiled: ValidateFunction | undefined;
  return (value: unknown) => (compiled ??= ajv.compile(schema))(value) === true;
}
const binding = lazy(bindingSchema);
const operation = lazy(operationSchema);
const text = z.string().min(1);
const result = z.discriminatedUnion("kind", [
  z
    .object({
      kind: z.literal("recorded"),
      value: z.object({ repositoryId: text, operationId: text.optional() }).strict(),
    })
    .strict(),
  z.object({ kind: z.literal("pending"), statusUrl: text.startsWith("/workspace/repositories/") }).strict(),
]);
const schema = z
  .object({
    currentStatePaths: z.record(text, z.array(text)).optional(),
    repositories: z.array(
      z
        .object({
          data: z.custom<RepositoryBinding>(binding),
          etag: text,
          clonePath: text.nullable(),
          contextStale: z.boolean(),
          canWrite: z.boolean().optional(),
          codeMap: z
            .object({
              state: z.enum(["ready", "building", "queued", "failed", "off", "none"]),
              commit: text.nullable(),
              age: z.number().nullable(),
              builtAt: z.iso.datetime().nullable().optional(),
              behind: z.boolean().optional(),
              codeFiles: z.number().nullable(),
              filesLeftOut: z.number().nullable(),
              errorCode: text.nullable(),
            })
            .strict(),
          activeRequestKeys: z.array(text),
        })
        .strict(),
    ),
    operations: z.array(
      z
        .object({
          data: z.custom<RepositoryOperation>(operation),
          startedAt: z.iso.datetime(),
          finishedAt: z.iso.datetime().nullable(),
          retryEligible: z.boolean(),
          previousStatus: z.custom<RepositoryStatus>((v) =>
            bindingSchema.$defs.RepositoryStatus.enum.some((s) => s === v),
          ),
        })
        .strict(),
    ),
    receipts: z.array(z.object({ projectId: text, key: text, body: text, result }).strict()),
  })
  .strict();
export function validateRepositoryState(value: unknown): value is RepositoryState {
  const checked = schema.safeParse(value);
  if (!checked.success) return false;
  const state = checked.data;
  const ids = state.repositories.map((r) => r.data.repository_id);
  return (
    new Set(ids).size === ids.length &&
    new Set(state.repositories.map((r) => r.data.project_id)).size === ids.length &&
    new Set(state.repositories.map((r) => r.data.url)).size === ids.length &&
    state.repositories.every(
      (r) =>
        normalizeRepositoryUrl(r.data.url) === r.data.url &&
        repositoryProfiles.includes(r.data.profile_ref) &&
        r.etag === repositoryEtag(r.data.repository_id, r.data.revision),
    ) &&
    new Set(state.operations.map((o) => o.data.operation_id)).size === state.operations.length &&
    state.operations.every((o) =>
      state.repositories.some(
        (r) => r.data.repository_id === o.data.repository_id && r.data.project_id === o.data.project_id,
      ),
    )
  );
}
