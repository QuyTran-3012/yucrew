import { z } from "@/lib/zod";

const text = z.string().min(1);
const nullable = text.nullable();
const reason = z.custom<NonNullable<import("../studio-client").StageRoute["reason"]>>(
  (value) => typeof value === "string" && value.length > 0,
);
export const runtimeFixtureSchema = z
  .object({
    running: z.array(
      z
        .object({
          projectId: text,
          projectName: text,
          requestKey: text,
          stageId: text,
          taskKey: nullable,
          cli: nullable,
          model: nullable,
          accountLabel: nullable,
          startedAt: text,
          heartbeatAt: nullable,
        })
        .strict(),
    ),
    runningTotal: z.number().int().nonnegative(),
    routes: z.array(
      z
        .object({
          id: text,
          label: text,
          cli: text,
          model: nullable,
          account: z.object({ id: text, label: z.string(), status: text }).strict().nullable(),
          reason: reason.nullable(),
        })
        .strict(),
    ),
    rolesProblem: nullable,
    roles: z.array(
      z
        .object({
          role: text,
          level: z.enum(["cheap", "strong", "risk"]),
          order: z.array(z.enum(["claude", "codex"])),
          choices: z.array(
            z
              .object({
                tier: z.enum(["cheap", "strong"]),
                cli: z.enum(["claude", "codex"]).nullable(),
                model: nullable,
                account: z.object({ id: text, label: text }).strict().nullable(),
                reason: reason.nullable(),
                nextTryAt: nullable,
                skipped: z.array(
                  z
                    .object({
                      cli: z.enum(["claude", "codex"]),
                      code: reason,
                      account: z.object({ id: text, label: text }).strict().nullable(),
                    })
                    .strict(),
                ),
              })
              .strict(),
          ),
        })
        .strict(),
    ),
    quota: z.array(
      z
        .object({
          cli: text,
          lastExhaustedAt: nullable,
          lastSucceededAt: nullable,
          state: z.enum(["unknown", "ok", "exhausted"]),
        })
        .strict(),
    ),
    profiles: z.array(
      z
        .object({
          id: text,
          cli: text,
          os: text,
          backend: nullable,
          status: text,
          lockReasons: z.array(text),
          certifiedVersion: nullable,
          installedVersion: nullable,
          certifiedAt: nullable,
          enabledAt: nullable,
          checkedAt: nullable,
          etag: text,
          revision: z.number().int().nonnegative(),
          recheckNeeded: z.boolean(),
          runningStages: z.number().int().nonnegative(),
          report: z
            .object({
              status: text,
              time: text,
              version: nullable,
              cases: z.array(z.object({ name: text, result: text, reasonCode: nullable }).strict()),
              exceptions: z.array(z.object({ code: text, text }).strict()),
            })
            .strict()
            .nullable(),
        })
        .strict(),
    ),
    accounts: z.array(
      z
        .object({
          id: text,
          provider: text,
          label: text,
          status: text,
          createdAt: text,
          revokedAt: nullable,
          usedBy: z.array(text),
          lastRunAt: nullable,
        })
        .strict(),
    ),
    slots: z
      .object({ inUse: z.number().int().nonnegative().nullable(), limit: z.number().int().positive() })
      .strict(),
  })
  .strict();
