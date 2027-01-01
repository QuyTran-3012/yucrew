import type { Skill } from "@/generated/contracts";
import { messages, type SystemDesignLocale } from "./messages";

export function SkillsDropped({
  locale,
  skills,
  firstPosition = 11,
}: {
  locale: SystemDesignLocale;
  skills: readonly Pick<Skill, "id" | "reason" | "stage">[];
  firstPosition?: number;
}) {
  const m = messages[locale];
  const dropped = skills.filter((skill) => skill.reason === "over_limit");
  if (!dropped.length) return null;
  return (
    <section
      aria-labelledby="skills-dropped-title"
      className="min-w-0 space-y-3 rounded-xl border border-border bg-card p-4 wrap-anywhere"
    >
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="skills-dropped-title" className="font-semibold">
          {m.skillsDropped}
        </h2>
        <span className="rounded-md border border-warning px-2 py-0.5 text-xs font-medium">
          {m.overLimit}
        </span>
      </div>
      <p className="text-sm text-muted-foreground">{m.droppedReason}</p>
      <ol className="list-decimal space-y-2 pl-6">
        {dropped.map((skill, index) => (
          <li key={`${skill.stage}:${skill.id}`} className="min-w-0 break-words">
            <span className="font-medium">{skill.id}</span>
            <span className="ml-2 text-sm text-muted-foreground">
              {m.position} {firstPosition + index}
            </span>
          </li>
        ))}
      </ol>
    </section>
  );
}
