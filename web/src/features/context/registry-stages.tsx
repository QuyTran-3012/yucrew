import { Select, SelectField } from "@/components/ui/select";
import type { AgentRegistry } from "@/lib/agent-management";
import { stageLabel } from "@/lib/registry";
import { roleNames } from "./messages";
import { registryMessages } from "./registry-messages";
type Stage = AgentRegistry["stages"][number];
export function RegistryStages({
  stages,
  selected,
  choose,
  locale,
}: {
  stages: Stage[];
  selected: string;
  choose: (id: string) => void;
  locale: "en" | "vi";
}) {
  const m = registryMessages[locale];
  const roles = [...new Set(stages.filter((s) => s.kind === "llm").map((s) => s.role))];
  const groups = [
    ...roles.map((role) => ({
      name: roleNames[role]?.[locale === "vi" ? 1 : 0] ?? role,
      stages: stages.filter((s) => s.kind === "llm" && s.role === role),
    })),
    { name: m.code, stages: stages.filter((s) => s.kind !== "llm" && s.kind !== "gate") },
    { name: m.gates, stages: stages.filter((s) => s.kind === "gate") },
  ].filter((g) => g.stages.length);
  const label = (s: Stage) => stageLabel(s.id, locale);
  return (
    <>
      <nav aria-label={m.stages} className="hidden rounded-lg border border-border bg-card p-3 lg:block">
        {groups.map((g) => (
          <section key={g.name} className="mb-3">
            <h2 className="px-2 text-sm text-muted-foreground">{g.name}</h2>
            {g.stages.map((s) => (
              <button
                key={s.id}
                type="button"
                aria-current={s.id === selected ? "true" : undefined}
                onClick={() => choose(s.id)}
                className="flex w-full justify-between rounded px-2 py-2 text-left hover:bg-muted aria-[current=true]:bg-selected aria-[current=true]:font-semibold"
              >
                <span>{label(s)}</span>
                {s.kind === "llm" && s.versionNumber !== null && <small>v{s.versionNumber}</small>}
              </button>
            ))}
          </section>
        ))}
      </nav>
      <SelectField className="lg:hidden" label={m.stage} layout="stacked">
        <Select className="w-full" value={selected} onChange={(e) => choose(e.target.value)}>
          {groups.map((g) => (
            <optgroup key={g.name} label={g.name}>
              {g.stages.map((s) => (
                <option key={s.id} value={s.id}>
                  {label(s)}
                  {s.versionNumber !== null ? ` · v${s.versionNumber}` : ""}
                </option>
              ))}
            </optgroup>
          ))}
        </Select>
      </SelectField>
    </>
  );
}
