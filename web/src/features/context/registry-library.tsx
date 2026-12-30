import { Checkbox } from "@/components/ui/checkbox";
import { useCallback, useEffect, useId, useState } from "react";
import type { components } from "@/generated/api";
import { useStudio } from "@/lib/studio-provider";
import { stageLabel } from "@/lib/registry";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Card } from "@/components/ui/card";
import { Select, SelectField } from "@/components/ui/select";
import { Table, TableCell, TableHead, TableRow } from "@/components/ui/table";
import {
  bounds,
  validLimit,
  type LibraryStage,
  type LibraryValues,
  type Limit,
  type LibraryPolicyView,
} from "./library-values";
import { libraryMessages, libraryCheck } from "./library-messages";
type Release = components["schemas"]["LibraryReleaseView"];
export function RegistryLibrary({
  policy,
  values,
  stages,
  onChange,
  disabled,
  stageEdited,
  checks,
  locale,
}: {
  policy: LibraryPolicyView;
  values: LibraryValues | null;
  stages: LibraryStage[];
  onChange: (value: LibraryValues) => void;
  disabled: boolean;
  stageEdited: boolean;
  checks?: unknown;
  locale: "en" | "vi";
}) {
  const { client } = useStudio();
  const m = libraryMessages[locale],
    id = useId();
  const [releases, setReleases] = useState<Release[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [busy, setBusy] = useState(false),
    [failed, setFailed] = useState(false);
  const load = useCallback(
    async (next?: string) => {
      if (!client) return;
      setBusy(true);
      setFailed(false);
      try {
        const result = await client.libraryReleases(next);
        if (result.kind !== "done") {
          setFailed(true);
          return;
        }
        setReleases((old) => (next ? [...old, ...result.value.items] : result.value.items));
        setCursor(result.value.nextCursor);
      } catch {
        setFailed(true);
      } finally {
        setBusy(false);
      }
    },
    [client],
  );
  useEffect(() => {
    void Promise.resolve().then(() => load());
  }, [load]);
  const current = values ?? { digest: "", cases: [], stages: [] };
  const locked = disabled || stageEdited;
  const reason = (r: Release) =>
    r.revokedRights
      ? m.rights
      : r.revokedOutdated
        ? m.outdated
        : r.state === "approved"
          ? m.approved
          : r.state === "verified"
            ? m.verified
            : m.draft;
  const selected = releases.find((r) => r.digest === current.digest);
  const canEdit = !!current.digest;
  const custom = current.stages.some((s) =>
    (Object.keys(bounds) as Limit[]).some((k) => s.limits[k] !== String(bounds[k])),
  );
  return (
    <Card className="min-w-0 space-y-4 p-5">
      <h3 className="text-lg font-semibold">{m.title}</h3>
      <p>
        {m.inUse}: {policy.policy ? (policy.version ?? m.noData) : m.noLibrary}
      </p>
      {stageEdited && <p>{m.exclusive}</p>}
      <SelectField label={m.release} layout="stacked" htmlFor={`${id}-release`}>
        <Select
          id={`${id}-release`}
          value={current.digest}
          disabled={locked || busy}
          onChange={(e) => {
            const release = releases.find((r) => r.digest === e.target.value);
            if (release?.state === "approved" && !release.revokedRights && !release.revokedOutdated)
              onChange({ ...current, digest: release.digest });
          }}
        >
          <option value="" disabled>
            {m.noLibrary}
          </option>
          {current.digest && !selected && (
            <option value={current.digest} disabled>
              {policy.version ?? m.noData}
            </option>
          )}
          {releases.map((r) => (
            <option
              key={r.digest}
              value={r.digest}
              disabled={r.state !== "approved" || r.revokedRights > 0 || r.revokedOutdated > 0}
            >
              {r.version} · {reason(r)}
            </option>
          ))}
        </Select>
      </SelectField>
      {failed && (
        <p role="alert">
          {m.error}{" "}
          <Button variant="outline" size="sm" onClick={() => void load(cursor ?? undefined)}>
            {m.retry}
          </Button>
        </p>
      )}
      {cursor && (
        <Button variant="outline" size="sm" disabled={busy} onClick={() => void load(cursor)}>
          {m.more}
        </Button>
      )}
      <h4 className="font-medium">{m.policy}</h4>
      <ul className="divide-y divide-border">
        {stages.map((stage) => (
          <li key={stage.stage_id} className="grid gap-x-3 py-2 sm:grid-cols-[8rem_minmax(0,1fr)]">
            <span className="font-medium">{stageLabel(stage.stage_id, locale)}</span>
            <span className="text-muted-foreground">{stage.kinds.map((k) => m.kinds[k]).join(" · ")}</span>
          </li>
        ))}
      </ul>
      <details open={custom || undefined} className="space-y-3">
        <summary className="cursor-pointer font-medium">
          {m.limitsTitle} · {custom ? m.limitsCustom : m.limitsDefault}
        </summary>
        <Table>
          <thead>
            <TableRow>
              <TableHead className="text-left">{m.stage}</TableHead>
              {Object.entries(m.limits).map(([k, v]) => (
                <TableHead key={k} className="px-2 text-left">
                  {v}
                </TableHead>
              ))}
            </TableRow>
          </thead>
          <tbody>
            {stages.map((stage) => (
              <TableRow key={stage.stage_id}>
                <TableHead scope="row" className="py-2 pr-4 text-left font-medium">
                  {stageLabel(stage.stage_id, locale)}
                </TableHead>
                {(Object.keys(bounds) as Limit[]).map((k) => {
                  const value =
                    current.stages.find((s) => s.stageId === stage.stage_id)?.limits[k] ??
                    String(stage[k] ?? "");
                  const invalid = !validLimit(value, bounds[k]);
                  const fieldId = `${id}-${stage.stage_id}-${k}`;
                  return (
                    <TableCell key={k} className="p-2">
                      <Input
                        id={fieldId}
                        className="w-full min-w-20 [--control-height:2rem]"
                        aria-label={`${stageLabel(stage.stage_id, locale)} · ${m.limits[k]}`}
                        type="number"
                        min={0}
                        max={bounds[k]}
                        step={1}
                        value={value}
                        disabled={locked || !canEdit}
                        aria-invalid={invalid}
                        aria-describedby={invalid ? `${fieldId}-error` : undefined}
                        onChange={(e) => {
                          const entries = current.stages.filter((s) => s.stageId !== stage.stage_id);
                          const limits = current.stages.find((s) => s.stageId === stage.stage_id)?.limits ?? {
                            foundation_tokens: String(stage.foundation_tokens ?? ""),
                            stack_tokens: String(stage.stack_tokens ?? ""),
                            total_tokens: String(stage.total_tokens ?? ""),
                          };
                          onChange({
                            ...current,
                            stages: [
                              ...entries,
                              { stageId: stage.stage_id, limits: { ...limits, [k]: e.target.value } },
                            ],
                          });
                        }}
                      />
                      {invalid && (
                        <p id={`${fieldId}-error`} className="text-sm text-danger">
                          {m.invalidLimit(bounds[k])}
                        </p>
                      )}
                    </TableCell>
                  );
                })}
              </TableRow>
            ))}
          </tbody>
        </Table>
        <Button
          variant="outline"
          size="sm"
          disabled={locked || !canEdit}
          onClick={() => onChange({ ...current, stages: [] })}
        >
          {m.defaults}
        </Button>
      </details>
      <label className="flex items-center gap-2">
        <Checkbox
          role="switch"
          checked={policy.pilotPassed && current.cases.length > 0}
          disabled={locked || !canEdit || !policy.pilotPassed || !selected}
          aria-describedby={`${id}-pilot`}
          onChange={(e) => onChange({ ...current, cases: e.target.checked ? (selected?.stacks ?? []) : [] })}
        />
        {m.cases}
      </label>
      {!policy.pilotPassed && <p id={`${id}-pilot`}>{m.pilot}</p>}
      {Array.isArray(checks) &&
        checks.map((c, i) => {
          const text = libraryCheck(c, locale);
          return text ? (
            <p key={i} role={c.passed ? "status" : "alert"}>
              {text}
            </p>
          ) : null;
        })}
    </Card>
  );
}
