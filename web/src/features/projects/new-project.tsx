"use client";
import { useEffect, useRef, useState } from "react";

import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { BootstrapDiff, BootstrapInput, BootstrapPreview, BootstrapTemplate } from "@/lib/studio-client";
import { messages } from "./messages";
import { RadioCard } from "@/components/radio-card";
import { PageHeader } from "@/components/page-header";
import { Card } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Select, SelectField } from "@/components/ui/select";
import { ProjectPreview } from "./project-preview";
import { BootstrapStatus } from "./bootstrap-status";
import { CreateRepository } from "./create-repository";
import { ProjectList } from "./project-list";
import { ExistingRepositorySetup } from "./existing/existing-repository-setup";
import { useIntentIdFromUrl, useProjectIdFromUrl } from "./existing/use-existing-repository";

type Values = {
  project_name: string;
  package_name: string;
  description: string;
  integrations: string[];
  domains: string[];
};
const initial: Values = {
  project_name: "",
  package_name: "",
  description: "",
  integrations: [],
  domains: [],
};
function NewRepositoryFromTemplate() {
  const { client } = useStudio();
  const { locale } = useLocale();
  const t = messages[locale];
  const [intentId, setIntentId] = useState<string | null>(null);
  useEffect(() => {
    const update = () => setIntentId(new URL(window.location.href).searchParams.get("intent"));
    update();
    window.addEventListener("popstate", update);
    return () => window.removeEventListener("popstate", update);
  }, []);
  const [templates, setTemplates] = useState<BootstrapTemplate[] | null>(null);
  const [templateIndex, setTemplateIndex] = useState(0);
  const [profile, setProfile] = useState("P1");
  const [values, setValues] = useState<Values>(initial);
  const [draft, setDraft] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [failedAction, setFailedAction] = useState<"load" | "preview">("load");
  const [retry, setRetry] = useState(0);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<{ input: BootstrapInput; result: BootstrapPreview } | null>(null);
  const [kept, setKept] = useState<BootstrapInput | null>(null);
  const [diff, setDiff] = useState<BootstrapDiff | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const serial = useRef(0);
  const [pendingInput, setPendingInput] = useState("");
  useEffect(() => {
    let active = true;
    if (client)
      client.bootstrapTemplates().then(
        (v) => {
          if (active) {
            setTemplates(v);
            setError("");
          }
        },
        (e) => {
          if (active) setError(e instanceof Error ? e.message : "load");
        },
      );
    return () => {
      active = false;
    };
  }, [client, retry]);
  const template = templates?.[templateIndex];
  const input: BootstrapInput | null = template
    ? {
        template: template.id,
        version: template.version,
        profile,
        options: {
          project_name: values.project_name,
          package_name: values.package_name,
          description: values.description,
          ...(profile === "P2" ? { integrations: values.integrations } : {}),
          ...(profile === "P3" ? { domains: values.domains } : {}),
        },
      }
    : null;
  const outdated = !!preview && JSON.stringify(preview.input) !== JSON.stringify(input);
  function valid(name: keyof Values, value: string | string[]) {
    const spec = template?.inputs.find((item) => item.name === name);
    if (!spec) return true;
    const items = Array.isArray(value) ? value : [value];
    try {
      return (
        items.length <= 20 &&
        new Set(items).size === items.length &&
        items.every(
          (v) =>
            (v.length > 0 || spec.mayBeEmpty) &&
            v.length <= spec.maxLength &&
            ((v.length === 0 && spec.mayBeEmpty) || new RegExp(spec.pattern).test(v)),
        )
      );
    } catch {
      return false;
    }
  }
  function check(name: keyof Values, value: string | string[]) {
    const ok = valid(name, value);
    setErrors((old) => ({ ...old, [name]: ok ? "" : "invalid" }));
    return ok;
  }
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!input || !client) return;
    let submitted = input;
    if (profile !== "P1" && draft) {
      const name = profile === "P2" ? "integrations" : "domains";
      const next = [...values[name], draft];
      const code = listError(name, next);
      if (code) {
        setErrors((old) => ({ ...old, [name]: code }));
        return;
      }
      setValues((old) => ({ ...old, [name]: next }));
      setDraft("");
      submitted = { ...input, options: { ...input.options, [name]: next } };
    }
    const fields: (keyof Values)[] = [
      "project_name",
      "package_name",
      "description",
      ...(profile === "P2" ? ["integrations" as const] : profile === "P3" ? ["domains" as const] : []),
    ];
    if (!fields.map((name) => check(name, submitted.options[name] as string | string[])).every(Boolean))
      return;
    if (profile === "P3" && !(submitted.options.domains as string[]).length) {
      setErrors((old) => ({ ...old, domains: "domainRequired" }));
      return;
    }
    const request = ++serial.current;
    setError("");
    setBusy(true);
    setPendingInput(JSON.stringify(submitted));
    try {
      const result = await client.bootstrapPreview(submitted);
      if (request !== serial.current) return;
      setPreview({ input: submitted, result });
      setSelected(result.files[0]?.path ?? null);
      setDiff(null);
      if (kept) {
        const comparison = await client.bootstrapCompare(kept, submitted);
        if (request === serial.current) setDiff(comparison);
      }
    } catch (e) {
      if (request !== serial.current) return;
      const code = e instanceof Error ? e.message : "";
      const field = (e as { input?: string })?.input;
      if (field) setErrors((old) => ({ ...old, [field]: "invalid" }));
      else if (code === "domains_required") setErrors((old) => ({ ...old, domains: "domainRequired" }));
      else {
        setFailedAction("preview");
        setError(code);
      }
    } finally {
      if (request === serial.current) setBusy(false);
    }
  }
  const listName = profile === "P2" ? "integrations" : "domains";
  function listError(name: keyof Values, items: string[]) {
    if (items.length > 20) return "limit";
    if (new Set(items).size !== items.length) return "duplicate";
    if (!valid(name, items)) return "pattern";
    return "";
  }
  function addItem() {
    const next = [...values[listName], draft];
    const code = listError(listName, next);
    if (!code) {
      setValues({ ...values, [listName]: next });
      setDraft("");
      setErrors({ ...errors, [listName]: "" });
    } else setErrors({ ...errors, [listName]: code });
  }
  return (
    <div className="space-y-6 min-w-0">
      <PageHeader title={t.title} description={t.subtitle} />
      {intentId ? (
        <BootstrapStatus
          key={intentId}
          id={intentId}
          onStart={() => {
            const url = new URL(window.location.href);
            url.searchParams.delete("intent");
            window.history.replaceState(null, "", url);
            setIntentId(null);
          }}
        />
      ) : (
        <>
          <Card className="text-sm text-muted-foreground">{t.designFlow}</Card>
          {error && (
            <div role="alert">
              {error === "templates_unavailable"
                ? t.unavailable
                : error === "session_required"
                  ? t.signedOut
                  : error === "response_lost"
                    ? t.lost
                    : t.error}{" "}
              <Button
                variant="outline"
                type="button"
                onClick={() => {
                  setError("");
                  if (failedAction === "load") setRetry((v) => v + 1);
                  else void submit({ preventDefault() {} } as React.FormEvent);
                }}
              >
                {t.retry}
              </Button>
            </div>
          )}
          {!templates && !error && <p>{t.loading}</p>}
          {templates?.length === 0 && <p>{t.empty}</p>}
          {template && (
            <div className="grid gap-6 lg:grid-cols-2 min-w-0">
              <Card>
                <form onSubmit={submit} className="space-y-4 min-w-0">
                  <SelectField label={t.template} layout="stacked">
                    <Select
                      className="block max-w-full"
                      value={templateIndex}
                      onChange={(e) => {
                        setTemplateIndex(Number(e.target.value));
                        setProfile(templates![Number(e.target.value)].profiles[0]);
                      }}
                    >
                      {templates!.map((v, i) => (
                        <option key={`${v.id}-${v.version}`} value={i}>
                          {v.stack} {v.version}
                        </option>
                      ))}
                    </Select>
                  </SelectField>
                  <fieldset className="space-y-2">
                    <legend className="font-medium">{t.profile}</legend>
                    {template.profiles.map((p) => (
                      <RadioCard
                        key={p}
                        name="profile"
                        value={p}
                        checked={profile === p}
                        onChange={() => {
                          setProfile(p);
                          setDraft("");
                          setErrors({});
                        }}
                      >
                        <strong>
                          {p} {profile === p && "✓"}
                        </strong>
                        <span className="block text-sm text-muted-foreground">
                          {t[p as "P1" | "P2" | "P3"]}
                        </span>
                      </RadioCard>
                    ))}
                  </fieldset>
                  {(["project_name", "package_name", "description"] as const).map((name) => (
                    <div key={name}>
                      <label className="block">
                        {t[name]}
                        {name === "description" ? (
                          <Textarea
                            className="block w-full"
                            value={values[name]}
                            onChange={(e) => setValues({ ...values, [name]: e.target.value })}
                          />
                        ) : (
                          <Input
                            className="block w-full"
                            value={values[name]}
                            onChange={(e) => setValues({ ...values, [name]: e.target.value })}
                            onBlur={() => check(name, values[name])}
                            aria-invalid={!!errors[name]}
                          />
                        )}
                      </label>
                      {errors[name] && <p role="alert">{t[errors[name] as "invalid"]}</p>}
                    </div>
                  ))}
                  {profile !== "P1" && (
                    <ProjectList
                      name={t[listName]}
                      items={values[listName]}
                      draft={draft}
                      setDraft={setDraft}
                      add={addItem}
                      error={errors[listName] ? t[errors[listName] as "invalid"] : ""}
                      remove={(v) =>
                        setValues({ ...values, [listName]: values[listName].filter((x) => x !== v) })
                      }
                      addLabel={t.add}
                      removeLabel={t.remove}
                    />
                  )}
                  <Button type="submit" disabled={busy && pendingInput === JSON.stringify(input)}>
                    {busy ? t.previewLoading : t.preview}
                  </Button>
                  {busy && <p role="status">{t.previewLoading}</p>}
                </form>
              </Card>
              {preview ? (
                <ProjectPreview
                  preview={preview}
                  outdated={outdated}
                  selected={selected}
                  setSelected={setSelected}
                  diff={diff}
                  keep={() => {
                    setKept(preview.input);
                    setDiff(null);
                  }}
                  t={t}
                />
              ) : (
                <Card className="text-muted-foreground">{t.emptyPreview}</Card>
              )}
            </div>
          )}

          {preview && !outdated && (
            <CreateRepository key={serial.current} input={preview.input} creation={preview.result.creation} />
          )}
        </>
      )}
    </div>
  );
}

export function NewProject() {
  const { locale } = useLocale();
  const projectIdFromUrl = useProjectIdFromUrl();
  const intentIdFromUrl = useIntentIdFromUrl();
  const [choice, setChoice] = useState<"choose" | "existing" | "template">("choose");
  // Liên kết tới một lần tạo repository mở thẳng trạng thái của nó, không qua màn chọn.
  if (choice === "template" || intentIdFromUrl) return <NewRepositoryFromTemplate />;
  if (choice === "existing" || projectIdFromUrl) return <ExistingRepositorySetup />;
  const t =
    locale === "vi"
      ? {
          title: "Dự án mới",
          description: "Chọn cách bắt đầu project.",
          existing: "Repository có sẵn",
          existingDescription: "Nối một repository GitHub đã có.",
          template: "Tạo repository mới",
          templateDescription: "Tạo repository từ một mẫu có sẵn.",
        }
      : {
          title: "New project",
          description: "Choose how to start your project.",
          existing: "Existing repository",
          existingDescription: "Connect an existing GitHub repository.",
          template: "Create a new repository",
          templateDescription: "Create a repository from a template.",
        };
  return (
    <div className="mx-auto w-full max-w-3xl space-y-6 min-w-0">
      <PageHeader title={t.title} description={t.description} />
      <div className="grid min-w-0 gap-4 sm:grid-cols-2">
        <button
          type="button"
          className="rounded-lg border border-border bg-card p-6 text-left text-card-foreground transition-colors hover:bg-accent focus-visible:outline-3 focus-visible:outline-offset-3 focus-visible:outline-ring"
          onClick={() => setChoice("existing")}
        >
          <span className="block text-lg font-semibold">{t.existing}</span>
          <span className="mt-2 block text-sm text-muted-foreground">{t.existingDescription}</span>
        </button>
        <button
          type="button"
          className="rounded-lg border border-border bg-card p-6 text-left text-card-foreground transition-colors hover:bg-accent focus-visible:outline-3 focus-visible:outline-offset-3 focus-visible:outline-ring"
          onClick={() => setChoice("template")}
        >
          <span className="block text-lg font-semibold">{t.template}</span>
          <span className="mt-2 block text-sm text-muted-foreground">{t.templateDescription}</span>
        </button>
      </div>
    </div>
  );
}
