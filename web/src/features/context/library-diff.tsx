import { stackName } from "@/features/library/names";
import { stageLabel } from "@/lib/registry";
import { libraryMessages } from "./library-messages";
import { bounds, type Limit } from "./library-values";
import { draftMessages } from "./draft-messages";
const record = (v: unknown): Record<string, unknown> =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
export function LibraryDiff({ old, next, locale }: { old: unknown; next: unknown; locale: "en" | "vi" }) {
  const m = libraryMessages[locale],
    d = draftMessages[locale];
  const before = record(old),
    after = record(next);
  const stages = (v: Record<string, unknown>) => (Array.isArray(v.stages) ? v.stages.map(record) : []);
  const previous = stages(before);
  const cases = (value: unknown) =>
    Array.isArray(value) ? value.map((id) => stackName(String(id))).join(", ") || d.none : m.noLibrary;
  return (
    <div className="space-y-2">
      <strong>{d.libraryRelease}</strong>
      <p>
        {old == null ? m.noLibrary : typeof before.version === "string" ? before.version : m.noData} →{" "}
        {typeof after.version === "string" ? after.version : m.noData}
      </p>
      <strong>{d.libraryPolicy}</strong>
      {stages(after).map((stage) => {
        const prior = previous.find((s) => s.stage_id === stage.stage_id);
        // Chưa có thư viện thì so với mức mặc định, để chỉ in thứ chủ dự án đã sửa.
        const limits = Object.keys(m.limits).filter(
          (k) => stage[k] !== (prior ? prior[k] : bounds[k as Limit]),
        );
        if (prior && limits.length === 0) return null;
        const kinds = Array.isArray(stage.kinds) ? stage.kinds : [];
        return (
          <div key={String(stage.stage_id)} className="space-y-1">
            <p className="font-medium">{stageLabel(String(stage.stage_id), locale)}</p>
            <p>{kinds.map((k) => m.kinds[k as keyof typeof m.kinds] ?? m.noData).join(" · ") || m.noData}</p>
            {limits.map((k) => (
              <p key={k}>
                {m.limits[k as keyof typeof m.limits]}: {m.before}{" "}
                {(typeof prior?.[k] === "number" ? prior[k] : bounds[k as Limit]).toLocaleString(locale)} →{" "}
                {m.after} {typeof stage[k] === "number" ? stage[k].toLocaleString(locale) : m.noData}
              </p>
            ))}
          </div>
        );
      })}
      <p>
        {m.cases}: {old == null ? d.none : cases(before.cases_stacks)} →{" "}
        {after.cases_stacks == null ? m.noData : cases(after.cases_stacks)}
      </p>
    </div>
  );
}
