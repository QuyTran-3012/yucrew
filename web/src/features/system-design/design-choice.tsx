import { messages, type SystemDesignLocale } from "./messages";

type Choice = "auto" | "always" | "skip";
type RequestKind = "feature" | "ui-feature" | "refactor" | "scaffold-design" | "bugfix" | "small-change";

export function DesignChoice({
  locale,
  value,
  hasCode,
  onChange,
  requestKind = "feature",
}: {
  locale: SystemDesignLocale;
  value: Choice;
  hasCode: boolean;
  onChange: (choice: Choice) => void;
  requestKind?: RequestKind;
}) {
  if (requestKind === "bugfix" || requestKind === "small-change") return null;
  const m = messages[locale];
  const options: { value: Choice; title: string; description: string }[] = [
    { value: "auto", title: m.automatic, description: m.automaticDescription },
    { value: "always", title: m.always, description: m.alwaysDescription },
    { value: "skip", title: m.skip, description: m.skipDescription },
  ];
  return (
    <fieldset className="min-w-0 space-y-3 rounded-xl border border-border bg-card p-4">
      <legend className="px-1 text-base font-semibold">{m.choiceTitle}</legend>
      <p className="text-sm text-muted-foreground">{m.choiceIntro}</p>
      <div className="space-y-2">
        {options.map((option) => {
          const disabled = option.value === "skip" && !hasCode;
          const reasonId = `design-choice-${option.value}-reason`;
          return (
            <label
              key={option.value}
              className="flex min-w-0 cursor-pointer items-start gap-3 rounded-lg border border-border p-3 has-[:disabled]:cursor-not-allowed has-[:disabled]:opacity-75"
            >
              <input
                type="radio"
                name="system-design-choice"
                value={option.value}
                checked={value === option.value}
                disabled={disabled}
                aria-describedby={disabled ? reasonId : undefined}
                onChange={() => onChange(option.value)}
                className="mt-1 size-4 accent-primary"
              />
              <span className="min-w-0 wrap-anywhere">
                <span className="block font-medium">{option.title}</span>
                <span className="block text-sm text-muted-foreground">{option.description}</span>
                {disabled && (
                  <span id={reasonId} className="mt-1 block text-sm text-warning-foreground">
                    {m.skipLocked}
                  </span>
                )}
              </span>
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}
