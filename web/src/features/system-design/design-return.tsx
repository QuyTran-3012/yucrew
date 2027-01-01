import { messages, type SystemDesignLocale } from "./messages";

export type DesignReturnTarget = "design" | "plan";

export function DesignReturn({
  locale,
  value,
  reason,
  onChange,
  onReasonChange,
  onSubmit,
}: {
  locale: SystemDesignLocale;
  value: DesignReturnTarget;
  reason: string;
  onChange: (target: DesignReturnTarget) => void;
  onReasonChange: (reason: string) => void;
  onSubmit: (target: DesignReturnTarget, reason: string) => void;
}) {
  const m = messages[locale];
  return (
    <form
      aria-label={m.returnForChanges}
      className="min-w-0 space-y-3 rounded-xl border border-border bg-card p-4 wrap-anywhere"
      onSubmit={(event) => {
        event.preventDefault();
        if (reason.trim()) onSubmit(value, reason.trim());
      }}
    >
      <fieldset className="space-y-2">
        <legend className="text-base font-semibold">{m.returnForChanges}</legend>
        <label className="flex min-w-0 cursor-pointer items-start gap-3 rounded-lg border border-border p-3">
          <input
            type="radio"
            name="design-return-target"
            value="design"
            checked={value === "design"}
            onChange={() => onChange("design")}
            className="mt-1 size-4 accent-primary"
          />
          <span className="min-w-0">
            <span className="block font-medium">{m.reviseDesign}</span>
            <span className="block text-sm text-muted-foreground">{m.reviseDesignEffect}</span>
          </span>
        </label>
        <label className="flex min-w-0 cursor-pointer items-start gap-3 rounded-lg border border-border p-3">
          <input
            type="radio"
            name="design-return-target"
            value="plan"
            checked={value === "plan"}
            onChange={() => onChange("plan")}
            className="mt-1 size-4 accent-primary"
          />
          <span className="min-w-0">
            <span className="block font-medium">{m.revisePlan}</span>
            <span className="block text-sm text-muted-foreground">{m.revisePlanEffect}</span>
          </span>
        </label>
      </fieldset>
      <label className="block space-y-1">
        <span className="text-sm font-medium">{m.reason}</span>
        <textarea
          required
          value={reason}
          onChange={(event) => onReasonChange(event.target.value)}
          rows={3}
          className="min-h-20 w-full min-w-0 rounded-lg border border-input bg-background p-3 text-sm"
        />
      </label>
      <button
        type="submit"
        disabled={!reason.trim()}
        className="rounded-lg bg-primary px-4 py-2 text-primary-foreground disabled:cursor-not-allowed disabled:opacity-60"
      >
        {m.confirmReturn}
      </button>
    </form>
  );
}
