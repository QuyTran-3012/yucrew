import type { AccountCli } from "../accounts";
import type {
  AssignmentChoice,
  AssignmentLevel,
  AssignmentRow,
  AssignmentsClient,
  AutomaticModel,
} from "../assignments";
import { accountsFixture } from "./accounts";
import type { Storage } from "./storage";

type Effort = "low" | "medium" | "high";
type Stored = {
  revision: number;
  choices: { accountId: string; model: string; effort?: Effort | null }[];
};
type State = {
  rows: Record<string, Stored>;
  automatic: Record<string, { revision: number; model: string }>;
  generations?: Record<string, number>;
};
const key = "aegisflow-fixture-assignments";
const id = (scope: string, item: string, level: string) => `${scope}:${item}:${level}`;
const tag = (name: string, revision: number) => `"${name}:${revision}"`;
const roles: { role: string; order: AccountCli[]; tier: "cheap" | "strong" | "risk"; stages: string[] }[] = [
  { role: "analyst", order: ["claude", "codex"], tier: "cheap", stages: ["intake", "learn"] },
  { role: "planner", order: ["claude", "codex"], tier: "strong", stages: ["plan"] },
  { role: "developer", order: ["codex", "claude"], tier: "risk", stages: ["implement"] },
  { role: "designer", order: ["claude", "codex"], tier: "strong", stages: ["ui_design", "ui_prototype"] },
  { role: "tester", order: ["claude", "codex"], tier: "strong", stages: ["reproduce"] },
  { role: "reviewer", order: ["claude", "codex"], tier: "strong", stages: ["review"] },
];

export function assignmentsFixture(options: { storage: Storage; online(): boolean }): AssignmentsClient {
  const accounts = accountsFixture(options);
  const read = (): State => {
    try {
      const raw = options.storage.getItem(key);
      if (raw) return JSON.parse(raw);
    } catch {}
    return { rows: {}, automatic: {} };
  };
  const write = (state: State) => options.storage.setItem(key, JSON.stringify(state));
  const refused = { kind: "refused", code: "offline" } as const;
  const stale = { kind: "stale" } as const;
  return {
    async assignments() {
      const state = read();
      const all = (await accounts.accounts()).clis.flatMap((group) =>
        group.accounts.map((account) => ({ ...account, cli: group.cli })),
      );
      const automatic = (["claude", "codex"] as const).flatMap((cli) =>
        (["cheap", "strong"] as const).map((tier): AutomaticModel => {
          const own = state.automatic[`${cli}:${tier}`];
          const model = own?.model ?? `sample-${tier}`;
          return {
            cli,
            tier,
            model,
            source: own ? "owner" : "default",
            revision: own?.revision ?? 0,
            etag: tag(`${cli}:${tier}`, state.generations?.[`auto:${cli}:${tier}`] ?? own?.revision ?? 0),
            accounts: all.filter(
              (a) => a.enabled && a.cli === cli && a.models.some((m) => m.model === model && m.allowed),
            ).length,
          };
        }),
      );
      const choice = (accountId: string, model: string, effort?: Effort | null): AssignmentChoice => {
        const account = all.find((a) => a.id === accountId);
        const code = !account
          ? "no_account"
          : !account.enabled
            ? "account_disabled"
            : !account.models.some((m) => m.model === model && m.allowed)
              ? "model_off"
              : account.state === "active"
                ? null
                : account.state === "off"
                  ? "account_disabled"
                  : account.state;
        return {
          accountId,
          accountLabel: account?.label ?? null,
          cli: account?.cli ?? null,
          model,
          effort: effort ?? null,
          code,
        };
      };
      const now = (choices: AssignmentChoice[]): AssignmentRow["now"] => {
        const index = choices.findIndex((c) => c.code === null);
        const picked = choices[index];
        return {
          cli: picked?.cli ?? null,
          model: picked?.model ?? null,
          effort: picked?.effort ?? null,
          account: picked ? { id: picked.accountId, label: picked.accountLabel ?? "" } : null,
          reason: picked
            ? index
              ? "earlier_unavailable"
              : "rule_order"
            : (choices[0]?.code ?? "no_account"),
          nextTryAt: picked ? null : (all.find((a) => a.nextTryAt)?.nextTryAt ?? null),
          skipped: (index < 0 ? choices : choices.slice(0, index)).map((c) => ({
            account: c.accountLabel ? { id: c.accountId, label: c.accountLabel } : null,
            cli: c.cli ?? "codex",
            code: c.code ?? "busy",
          })),
        };
      };
      const rows = roles.flatMap(({ role, order, tier, stages }) =>
        (tier === "risk" ? (["normal", "hard"] as const) : ([""] as const)).flatMap(
          (level: AssignmentLevel): AssignmentRow[] => {
            const wanted = tier === "risk" ? (level === "hard" ? "strong" : "cheap") : tier;
            const auto = order.flatMap((cli) => {
              const model = automatic.find((a) => a.cli === cli && a.tier === wanted)!.model!;
              return all.filter((a) => a.cli === cli).map((a) => choice(a.id, model));
            });
            const parent = state.rows[id("role", role, level)];
            return ["role", ...(tier === "risk" && level === "normal" ? [] : stages)].map((name, index) => {
              const scope = index ? "stage" : "role";
              const item = index ? name : role;
              const rowLevel = index ? "" : level;
              const own = state.rows[id(scope, item, rowLevel)];
              const used = own?.choices.length ? own : parent?.choices.length ? parent : null;
              const choices = used ? used.choices.map((c) => choice(c.accountId, c.model, c.effort)) : [];
              return {
                scope,
                item,
                role,
                level: rowLevel,
                label: item,
                source: !used ? "automatic" : used === own && index ? "stage" : "role",
                revision: own?.choices.length ? own.revision : 0,
                etag: tag(
                  id(scope, item, rowLevel),
                  state.generations?.[id(scope, item, rowLevel)] ?? own?.revision ?? 0,
                ),
                choices,
                now: now(used ? choices : auto),
              };
            });
          },
        ),
      );
      for (const item of ["ask", "report", "skill_search", "manager"]) {
        const name = id("work", item, "");
        const own = state.rows[name];
        const choices = own?.choices.map((c) => choice(c.accountId, c.model, c.effort)) ?? [];
        const tier = item === "manager" ? "strong" : "cheap";
        const auto = (["claude", "codex"] as const).flatMap((cli) => {
          const model = automatic.find((a) => a.cli === cli && a.tier === tier)!.model!;
          return all.filter((a) => a.cli === cli).map((a) => choice(a.id, model));
        });
        rows.push({
          scope: "work",
          item,
          role: "",
          level: "",
          label: item,
          source: own ? "work" : "automatic",
          revision: own?.revision ?? 0,
          etag: tag(name, state.generations?.[name] ?? own?.revision ?? 0),
          choices,
          now: now(own ? choices : auto),
        });
      }
      const model = (role: string) => rows.find((r) => r.scope === "role" && r.role === role)?.now.model;
      return {
        rows,
        etag: tag(
          "assignments",
          Object.entries(state.generations ?? {})
            .filter(([k]) => !k.startsWith("auto:"))
            .reduce((n, [, v]) => n + v, 0),
        ),
        automatic,
        options: all.map((a) => ({
          accountId: a.id,
          label: a.label,
          cli: a.cli,
          kind: a.kind ?? "unknown",
          models: a.models.filter((m) => m.allowed && m.status === "available").map((m) => m.model),
        })),
        sameModel: !!model("reviewer") && model("reviewer") === model("developer"),
      };
    },
    async setAssignment({ scope, item, level, revision, choices, etag }) {
      if (!options.online()) return refused;
      const state = read();
      const role = roles.find((r) => (scope === "role" ? r.role === item : r.stages.includes(item)));
      if (!role && !(scope === "work" && ["ask", "report", "skill_search", "manager"].includes(item)))
        return { kind: "refused", code: "unknown_item" };
      if (!(scope === "role" && role?.tier === "risk" ? ["normal", "hard"] : [""]).includes(level))
        return { kind: "refused", code: "unknown_level" };
      const name = id(scope, item, level);
      if (
        (state.rows[name]?.revision ?? 0) !== revision ||
        etag !== tag(name, state.generations?.[name] ?? state.rows[name]?.revision ?? 0)
      )
        return stale;
      if (choices.length > 20) return { kind: "refused", code: "too_many_choices" };
      if (new Set(choices.map((c) => JSON.stringify([c.accountId, c.model]))).size !== choices.length)
        return { kind: "refused", code: "duplicate_choice" };
      const all = (await accounts.accounts()).clis.flatMap((group) => group.accounts);
      for (const choice of choices) {
        const account = all.find((a) => a.id === choice.accountId);
        if (!account) return { kind: "refused", code: "unknown_account" };
        if (!account.models.some((m) => m.model === choice.model && m.allowed && m.status === "available"))
          return { kind: "refused", code: "model_not_allowed" };
        if (choice.effort && choice.model.startsWith("claude-haiku"))
          return { kind: "refused", code: "effort_not_supported" };
      }
      const generation = (state.generations?.[name] ?? state.rows[name]?.revision ?? 0) + 1;
      state.generations ??= {};
      state.generations[name] = generation;
      if (choices.length) state.rows[name] = { revision: generation, choices };
      else delete state.rows[name];
      write(state);
      return { kind: "recorded", value: { revision: choices.length ? generation : 0 } };
    },
    async setAutomaticModel({ cli, tier, model, revision, etag }) {
      if (!options.online()) return refused;
      const state = read();
      const name = `${cli}:${tier}`;
      if (
        (state.automatic[name]?.revision ?? 0) !== revision ||
        etag !== tag(name, state.generations?.[`auto:${name}`] ?? state.automatic[name]?.revision ?? 0)
      )
        return stale;
      if (model !== null) {
        const group = (await accounts.accounts()).clis.find((g) => g.cli === cli);
        if (!group?.accounts.some((a) => a.enabled && a.models.some((m) => m.model === model && m.allowed)))
          return { kind: "refused", code: "model_not_allowed" };
      }
      const generation = (state.generations?.[`auto:${name}`] ?? state.automatic[name]?.revision ?? 0) + 1;
      state.generations ??= {};
      state.generations[`auto:${name}`] = generation;
      if (model) state.automatic[name] = { revision: generation, model };
      else delete state.automatic[name];
      write(state);
      return { kind: "recorded", value: { revision: model ? generation : 0 } };
    },
    async resetAssignments({ rows, etag }) {
      if (!options.online()) return refused;
      const state = read();
      const currentTag = tag(
        "assignments",
        Object.entries(state.generations ?? {})
          .filter(([k]) => !k.startsWith("auto:"))
          .reduce((n, [, v]) => n + v, 0),
      );
      if (
        etag !== currentTag ||
        rows.some((r) => (state.rows[id(r.scope, r.item, r.level)]?.revision ?? 0) !== r.revision)
      )
        return stale;
      if (Object.keys(state.rows).some((name) => !rows.some((r) => id(r.scope, r.item, r.level) === name)))
        return { kind: "refused", code: "revision_conflict" };
      state.generations ??= {};
      for (const r of rows) {
        const name = id(r.scope, r.item, r.level);
        if (state.rows[name])
          state.generations[name] = (state.generations[name] ?? state.rows[name].revision) + 1;
        delete state.rows[name];
      }
      write(state);
      return { kind: "recorded", value: { removed: rows.filter((r) => r.revision > 0).length } };
    },
  };
}
