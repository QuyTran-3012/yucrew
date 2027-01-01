import { useId } from "react";
import { messages, type SystemDesignLocale } from "./messages";

export type OutsideStackDecision = "continue" | "change" | "wait";

export function OutsideStackChoice({
  locale,
  value,
  onChange,
  packageName,
  canImportLibrary = false,
  disabled = false,
}: {
  locale: SystemDesignLocale;
  value: OutsideStackDecision | null;
  onChange: (choice: OutsideStackDecision) => void;
  packageName?: string;
  canImportLibrary?: boolean;
  disabled?: boolean;
}) {
  const m = messages[locale];
  const id = useId();
  const choices: { value: OutsideStackDecision; title: string; description: string; disabled?: boolean }[] = [
    { value: "continue", title: m.continueOutside, description: m.continueOutsideEffect },
    { value: "change", title: m.changeStack, description: m.changeStackEffect },
    { value: "wait", title: m.addLibrary, description: m.addLibraryEffect, disabled: !canImportLibrary },
  ];
  return (
    <section
      aria-labelledby={`${id}-title`}
      className="min-w-0 space-y-3 rounded-xl border border-border bg-card p-4 wrap-anywhere"
    >
      <h2 id={`${id}-title`} className="text-base font-semibold">
        {m.outsideChoice}
        {packageName ? ` · ${packageName}` : ""}
      </h2>
      <fieldset className="space-y-2">
        <legend className="sr-only">{m.outsideChoice}</legend>
        {choices.map((choice) => {
          const reasonId = `${id}-locked`;
          return (
            <label
              key={choice.value}
              className="flex min-w-0 cursor-pointer items-start gap-3 rounded-lg border border-border p-3 has-[:disabled]:cursor-not-allowed has-[:disabled]:opacity-75"
            >
              <input
                type="radio"
                name={id}
                value={choice.value}
                checked={value === choice.value}
                disabled={choice.disabled || disabled}
                aria-describedby={choice.disabled ? reasonId : undefined}
                onChange={() => onChange(choice.value)}
                className="mt-1 size-4 accent-primary"
              />
              <span className="min-w-0">
                <span className="block font-medium">{choice.title}</span>
                <span className="block text-sm text-muted-foreground">{choice.description}</span>
                {choice.disabled && (
                  <span id={reasonId} className="mt-1 block text-sm text-warning-foreground">
                    {m.libraryLocked}
                  </span>
                )}
              </span>
            </label>
          );
        })}
      </fieldset>
      <p className="text-sm text-muted-foreground">{m.planChanged}</p>
    </section>
  );
}
