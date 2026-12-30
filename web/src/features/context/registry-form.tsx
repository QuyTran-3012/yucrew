import { Checkbox } from "@/components/ui/checkbox";
import { Textarea } from "@/components/ui/textarea";
import { Input } from "@/components/ui/input";
import { Select, SelectField } from "@/components/ui/select";
import { AskButton } from "@/features/ask-manager/ask-button";
import { useId } from "react";
import { Card } from "@/components/ui/card";
import type { AgentRegistry } from "@/lib/agent-management";
import { stageLabel } from "@/lib/registry";
import { messages as fleetMessages } from "@/features/fleet/messages";
import { skillReasons } from "./registry-messages";
import { formMessages } from "./form-messages";
import { invalidFields, type FormValues } from "./form-values";

type Stage = AgentRegistry["stages"][number];
export function RegistryForm({
  stage,
  stages,
  values,
  onChange,
  disabled,
  locale,
}: {
  stage: Stage;
  stages: Stage[];
  values: FormValues;
  onChange: (values: FormValues) => void;
  disabled: boolean;
  locale: "en" | "vi";
}) {
  const id = useId(),
    m = formMessages[locale],
    f = fleetMessages[locale];
  const invalid = invalidFields(values);
  const shared = stages
    .filter((s) => s.kind === "llm" && s.role === stage.role && s.id !== stage.id)
    .map((s) => stageLabel(s.id, locale));
  const options = [
    ["claude,codex", "Claude → Codex"],
    ["codex,claude", "Codex → Claude"],
    ["claude", m.claudeOnly],
    ["codex", m.codexOnly],
  ];
  const order = values.cliOrder.join(",");
  if (!options.some(([key]) => key === order)) options.push([order, values.cliOrder.join(" → ")]);
  const update = (edit: Partial<FormValues>) => onChange({ ...values, ...edit });
  const fieldClass = "w-full";
  const sharedText = shared.length > 0 && (
    <small className="block text-muted-foreground">
      {m.also}: {shared.join(", ")}
    </small>
  );
  return (
    <Card className="space-y-4 p-5">
      <h3 className="text-lg font-semibold">{m.title}</h3>
      <div className="space-y-1">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span>{m.prompt}</span>
          {!disabled && (
            <AskButton
              locale={locale}
              action="draft"
              stageId={stage.id}
              name={stageLabel(stage.id, locale)}
            />
          )}
        </div>
        <Textarea
          aria-label={m.prompt}
          className={fieldClass}
          rows={7}
          value={values.prompt}
          disabled={disabled}
          onChange={(e) => update({ prompt: e.target.value })}
        />
        <small className="block">{m.count(values.prompt.length)}</small>
      </div>
      <fieldset className="space-y-2">
        <legend>{m.skills}</legend>
        {stage.settings?.skills.length ? (
          stage.settings.skills.map((skill) => (
            <div key={skill.id}>
              <label className="flex items-center gap-2">
                <Checkbox
                  checked={values.skills.includes(skill.id)}
                  disabled={disabled || !skill.available}
                  onChange={(e) =>
                    update({
                      skills: e.target.checked
                        ? [...values.skills, skill.id]
                        : values.skills.filter((x) => x !== skill.id),
                    })
                  }
                />
                <span>{skill.summary}</span>
              </label>
              {!skill.available && (
                <small className="block text-muted-foreground">
                  {skillReasons[skill.reason ?? ""]?.[locale === "vi" ? 1 : 0] ?? m.missing}
                </small>
              )}
            </div>
          ))
        ) : (
          <p>{m.none}</p>
        )}
      </fieldset>
      <div className="grid gap-4 sm:grid-cols-2">
        <SelectField label={m.order} layout="stacked">
          <Select
            aria-label={m.order}
            className="w-full"
            value={order}
            disabled={disabled}
            onChange={(e) => update({ cliOrder: e.target.value ? e.target.value.split(",") : [] })}
          >
            {options.map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
          </Select>
          {sharedText}
        </SelectField>
        <SelectField label={m.model} layout="stacked">
          <Select
            aria-label={m.model}
            className="w-full"
            value={values.modelTier}
            disabled={disabled}
            onChange={(e) => update({ modelTier: e.target.value })}
          >
            {stage.settings?.modelTier === "risk" && <option value="risk">{f.byTaskRisk}</option>}
            <option value="strong">{f.strong}</option>
            <option value="cheap">{f.lowCost}</option>
          </Select>
          {sharedText}
        </SelectField>
        {(
          [
            ["tokenLimit", m.tokens],
            ["minutes", m.minutes],
          ] as const
        ).map(([key, label]) => (
          <label key={key} className="block space-y-1">
            <span>{label}</span>
            <Input
              className={fieldClass}
              aria-label={label}
              type="number"
              step="1"
              value={values[key]}
              disabled={disabled}
              aria-invalid={invalid.includes(key) || undefined}
              aria-describedby={invalid.includes(key) ? `${id}-${key}` : undefined}
              onChange={(e) => update({ [key]: e.target.value })}
            />
            {invalid.includes(key) && (
              <small id={`${id}-${key}`} className="block text-destructive">
                {m.invalid}
              </small>
            )}
          </label>
        ))}
      </div>
    </Card>
  );
}
