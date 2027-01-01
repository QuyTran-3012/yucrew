"use client";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Checkbox } from "@/components/ui/checkbox";
import { Select } from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { useLocale } from "@/lib/i18n/provider";
import { stageLabel } from "@/lib/registry";
import { useStudio } from "@/lib/studio-provider";
import type { AddResult, Condition, Preview, Selection, SkillSearch } from "@/lib/skill-add";
import { words as searchWords } from "./skill-add-messages";
import { messages, conditionSentence } from "./messages";

const words = {
  en: {
    verdict: { use: "Recommended", maybe: "Use with care", avoid: "Not recommended" },
    fits: "Fits",
    allStages: "Select every AI stage",
    when: "Used when",
    request_type: "Request types",
    package: "Packages",
    file: "Files",
    scope: "Applies to",
    all: "All of YuCrew",
    chosen: "Choose projects",
    keep: "Where to keep the skill",
    app: "In YuCrew",
    repo: "In the project repository",
    folder: "Folder in",
    root: "Repository root",
    overlap: "Overlap",
    findings: "Risk",
    parts: "Plugin parts",
    used: "Used",
    unused: "Not installed",
    preview: "Preview",
    loading: "Loading preview",
    error: "Could not load preview.",
    dangerous: "This skill is dangerous and cannot be added.",
    none: "No data",
    noOverlap: "No overlap with existing skills",
    noRisks: "No risks found",
    chooseStage: "Choose at least one stage",
    chooseProject: "Choose at least one project",
    folderError: "Could not load folders.",
    retry: "Try again",
    relations: { same: "Same", overlap: "Overlap", conflict: "Conflict" },
    severity: { info: "Information", warning: "Warning", danger: "Danger" },
    finding: {
      script: "Script",
      network: "Network access",
      secret: "Secret required",
      odd_command: "Unusual command",
      hidden_text: "Hidden text",
      too_large: "Too large",
      no_license: "No license",
      binary: "Binary file",
    },
    part: { skill: "Skill", hook: "Hook", command: "Command", mcp: "MCP" },
    blocked: {
      skill_limit: "The stage skill limit has been reached.",
      dangerous: "This skill is dangerous.",
      same_name: "A skill with this name already exists.",
      mcp_not_supported: "External MCP servers are not supported.",
      stale_revision: "The search changed. Reload it.",
    },
    prs: "Pull requests",
    add: "Add skill",
    draft: "Save as draft, approve later",
    proposal: "Save as a suggestion",
    confirm: "Add this skill?",
    confirmDraft: "Save this draft?",
    submit: "Add",
    save: "Save",
    cancel: "Cancel",
    noEvaluation: "This skill has no evaluation yet.",
    effective: "Takes effect for requests created after approval.",
    repoEffective: "Takes effect after you merge the draft pull requests.",
    added: "Added. Takes effect for new requests.",
    drafted: "Draft created. Approve it in Agent Registry.",
    proposed: "Suggestion saved. External MCP does not run yet.",
    review: "Review in Agent Registry",
    failed: "Could not save. Please try again.",
  },
  vi: {
    verdict: { use: "Nên dùng", maybe: "Cân nhắc", avoid: "Không nên dùng" },
    fits: "Hợp với",
    allStages: "Chọn mọi stage dùng AI",
    when: "Bật khi",
    request_type: "Loại yêu cầu",
    package: "Gói",
    file: "File",
    scope: "Áp dụng cho",
    all: "Toàn bộ YuCrew",
    chosen: "Chọn project",
    keep: "Lưu skill ở đâu",
    app: "Trong YuCrew",
    repo: "Trong repo của project",
    folder: "Thư mục trong",
    root: "Gốc repo",
    overlap: "Trùng lặp",
    findings: "Rủi ro",
    parts: "Các phần của plugin",
    used: "Được dùng",
    unused: "Không cài",
    preview: "Xem trước",
    loading: "Đang tải xem trước",
    error: "Không tải được xem trước.",
    dangerous: "Skill này nguy hiểm và không thể thêm.",
    none: "Chưa có số liệu",
    noOverlap: "Không trùng skill nào đang có",
    noRisks: "Không thấy rủi ro nào",
    chooseStage: "Chọn ít nhất một stage",
    chooseProject: "Chọn ít nhất một project",
    folderError: "Không tải được thư mục.",
    retry: "Thử lại",
    relations: { same: "Giống", overlap: "Trùng một phần", conflict: "Mâu thuẫn" },
    severity: { info: "Thông tin", warning: "Cảnh báo", danger: "Nguy hiểm" },
    finding: {
      script: "Script",
      network: "Truy cập mạng",
      secret: "Cần khóa bí mật",
      odd_command: "Lệnh lạ",
      hidden_text: "Văn bản ẩn",
      too_large: "Quá lớn",
      no_license: "Không có giấy phép",
      binary: "File nhị phân",
    },
    part: { skill: "Skill", hook: "Hook", command: "Lệnh", mcp: "MCP" },
    blocked: {
      skill_limit: "Stage đã đạt giới hạn skill.",
      dangerous: "Skill này nguy hiểm.",
      same_name: "Đã có skill cùng tên.",
      mcp_not_supported: "Chưa hỗ trợ MCP bên ngoài.",
      stale_revision: "Lượt tìm đã thay đổi. Hãy tải lại.",
    },
    prs: "Pull request",
    add: "Thêm skill",
    draft: "Lưu nháp, duyệt sau",
    proposal: "Lưu đề xuất",
    confirm: "Thêm skill này?",
    confirmDraft: "Lưu bản nháp này?",
    submit: "Thêm",
    save: "Lưu",
    cancel: "Hủy",
    noEvaluation: "Skill này chưa có bài đánh giá.",
    effective: "Có hiệu lực với yêu cầu tạo sau khi duyệt.",
    repoEffective: "Có hiệu lực sau khi bạn gộp các PR nháp.",
    added: "Đã thêm. Có hiệu lực từ yêu cầu mới.",
    drafted: "Đã tạo bản nháp. Duyệt tại Agent Registry.",
    proposed: "Đã lưu đề xuất. MCP bên ngoài chưa chạy.",
    review: "Xem tại Agent Registry",
    failed: "Không lưu được. Vui lòng thử lại.",
  },
} as const;
type Props = {
  search: SkillSearch;
  community?: ReactNode;
  stages: { id: string }[];
  projects: { projectId: string; name: string }[];
  onReload?: (search: SkillSearch) => void;
  onStale?: (code: string) => void;
  onAdded?: () => void;
};
/** Chỉ nêu stage sắp đầy hoặc phải bỏ bớt skill, để danh sách không dài theo số project. */
const nearLimit = (count: { after: number; limit: number; leftOut: string[] }) =>
  count.leftOut.length > 0 || count.after >= count.limit - 1;

export function SkillTicket({ search, community, stages, projects, onReload, onStale, onAdded }: Props) {
  const { client } = useStudio();
  const { locale } = useLocale();
  const m = words[locale];
  const ticket = search.ticket!;
  const [selectedStages, setStages] = useState(ticket.stages);
  const [conditions, setConditions] = useState<Condition[]>(ticket.when);
  const [scope, setScope] = useState<"all" | "chosen">("all");
  const [selectedProjects, setProjects] = useState<string[]>([]);
  const [place, setPlace] = useState<"aegisflow" | "repository">("aegisflow");
  const [folders, setFolders] = useState<Record<string, { path: string; label: string }[]>>({});
  const [paths, setPaths] = useState<Record<string, string>>({});
  const [response, setResponse] = useState<{
    selection: Selection;
    revision: number;
    preview: Preview | null;
  } | null>(null);
  const [folderError, setFolderError] = useState(false);
  const [folderRetry, setFolderRetry] = useState(0);
  const [dialog, setDialog] = useState<"add" | "draft" | null>(null);
  const [result, setResult] = useState<AddResult | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const intention = useRef<{ signature: string; key: string } | null>(null);
  const selection = useMemo<Selection>(
    () => ({
      stages: selectedStages,
      when: conditions
        .map((c) => ({ ...c, values: [...new Set(c.values.map((v) => v.trim()).filter(Boolean))] }))
        .filter((c) => c.kind === "always" || c.values.length),
      target:
        place === "repository" && scope === "chosen"
          ? {
              place: "repository",
              projects: selectedProjects.map((projectId) => ({ projectId, folder: paths[projectId] ?? "" })),
            }
          : { place: "aegisflow", projects: scope === "all" ? "all" : selectedProjects },
    }),
    [selectedStages, conditions, place, scope, selectedProjects, paths],
  );
  useEffect(() => {
    if (!client) return;
    let current = true;
    const timer = setTimeout(
      () =>
        client
          .previewSkillSearch(search.id, selection)
          .then((result) => {
            if (current) {
              setResponse({ selection, revision: search.revision, preview: result });
              if (result.blocked.includes("stale_revision")) {
                onStale?.("stale_revision");
                void client
                  .skillSearch(search.id)
                  .then((fresh) => {
                    if (current) onReload?.(fresh);
                  })
                  .catch(() => {});
              }
            }
          })
          .catch((reason: unknown) => {
            if (current) {
              setResponse({ selection, revision: search.revision, preview: null });
              if (reason instanceof Error && reason.message === "stale_revision") {
                onStale?.("stale_revision");
                void client
                  .skillSearch(search.id)
                  .then((fresh) => {
                    if (current) onReload?.(fresh);
                  })
                  .catch(() => {});
              }
            }
          }),
      300,
    );
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [client, search.id, search.revision, selection, onReload, onStale]);
  useEffect(() => {
    intention.current = null;
  }, [selection]);
  const latest = response?.selection === selection && response.revision === search.revision ? response : null;
  const preview = latest?.preview;
  useEffect(() => {
    if (!client || place !== "repository" || scope !== "chosen") return;
    let current = true;
    Promise.all(selectedProjects.map(async (id) => [id, (await client.skillFolders(id)).folders] as const))
      .then((entries) => {
        if (current) {
          setFolders(Object.fromEntries(entries));
          setFolderError(false);
        }
      })
      .catch(() => {
        if (current) setFolderError(true);
      });
    return () => {
      current = false;
    };
  }, [client, place, scope, selectedProjects, folderRetry]);
  const toggle = (items: string[], value: string) =>
    items.includes(value) ? items.filter((x) => x !== value) : [...items, value];
  const submit = async () => {
    if (!client || !dialog || busy) return;
    const payload = { ...selection, asDraft: dialog === "draft" };
    const signature = JSON.stringify([search.id, search.revision, payload]);
    if (intention.current?.signature !== signature)
      intention.current = { signature, key: crypto.randomUUID() };
    setBusy(true);
    setSubmitError(null);
    try {
      const answer = await client.addSkillSearch(search.id, payload, search.etag, intention.current.key);
      setResult(answer);
      setDialog(null);
      if (answer.result === "added") onAdded?.();
    } catch (e) {
      if (e instanceof Error && e.message === "stale_revision") {
        onStale?.("stale_revision");
        try {
          onReload?.(await client.skillSearch(search.id));
        } catch {
          setSubmitError(e instanceof Error ? e.message : "unknown");
        }
        setDialog(null);
      } else setSubmitError(e instanceof Error ? e.message : "unknown");
    } finally {
      setBusy(false);
    }
  };
  const candidate = search.candidates.find((c) => c.id === ticket.candidateId);
  const blockers = preview?.blocked.filter((code) => ticket.kind !== "mcp" || code !== "mcp_not_supported");
  const canSubmit =
    !!preview &&
    blockers?.length === 0 &&
    selectedStages.length > 0 &&
    (scope === "all" || selectedProjects.length > 0);
  const sentence = conditionSentence(
    {
      packages: conditions.filter((c) => c.kind === "package").flatMap((c) => c.values),
      files: conditions.filter((c) => c.kind === "file").flatMap((c) => c.values),
      request: conditions.filter((c) => c.kind === "request_type").flatMap((c) => c.values),
      signals: [],
    },
    locale,
  );
  return (
    <section className="min-w-0 space-y-4 rounded-md border border-border p-4">
      {community}
      <div className="@container">
        <div className="grid gap-4 @3xl:grid-cols-2">
          <div className="space-y-4">
            <h3 className="font-semibold">{m.verdict[ticket.verdict] ?? m.none}</h3>
            <p>{ticket.reason}</p>
            {ticket.outsideStages && <p>{ticket.outsideStages}</p>}
            {ticket.dangerous && <p role="alert">{m.dangerous}</p>}
            <div>
              <strong>{m.overlap}</strong>
              {ticket.overlaps.length ? (
                ticket.overlaps.map((o, i) => (
                  <p key={i}>
                    {o.skill} · {m.relations[o.relation] ?? m.none} · {o.note}
                  </p>
                ))
              ) : (
                <p>{m.noOverlap}</p>
              )}
            </div>
            <div>
              <strong>{m.findings}</strong>
              {ticket.findings.length ? (
                ticket.findings.map((f, i) => (
                  <p key={i}>
                    {m.finding[f.code] ?? m.none} · {m.severity[f.severity] ?? m.none}
                    {f.file && ` · ${f.file}`}
                    {f.line !== null && `:${f.line}`}
                  </p>
                ))
              ) : (
                <p>{m.noRisks}</p>
              )}
            </div>
            {ticket.parts.length > 0 && (
              <div>
                <strong>{m.parts}</strong>
                {ticket.parts.map((p, i) => (
                  <p key={i}>
                    {m.part[p.kind] ?? m.none} · {p.name} · {p.used ? m.used : m.unused}
                  </p>
                ))}
              </div>
            )}
          </div>
          <div className="space-y-4">
            <fieldset className="space-y-2">
              <legend>{m.fits}</legend>
              <div className="grid grid-cols-2 gap-3">
                {stages.map((stage) => (
                  <label key={stage.id}>
                    <Checkbox
                      checked={selectedStages.includes(stage.id)}
                      onChange={() => setStages(toggle(selectedStages, stage.id))}
                    />{" "}
                    {stageLabel(stage.id, locale)}
                  </label>
                ))}
              </div>
              <Button variant="outline" onClick={() => setStages(stages.map((s) => s.id))}>
                {m.allStages}
              </Button>
            </fieldset>
            <fieldset className="space-y-2">
              <legend>{m.when}</legend>
              <p>{sentence}</p>
              <fieldset>
                <legend>{m.request_type}</legend>
                {Object.entries(messages[locale].requestTypes).map(([value, label]) => (
                  <label className="block" key={value}>
                    <Checkbox
                      checked={
                        conditions.find((c) => c.kind === "request_type")?.values.includes(value) ?? false
                      }
                      onChange={() => {
                        const values = toggle(
                          conditions.find((c) => c.kind === "request_type")?.values ?? [],
                          value,
                        );
                        setConditions([
                          ...conditions.filter((c) => c.kind !== "request_type" && c.kind !== "always"),
                          ...(values.length ? [{ kind: "request_type" as const, values }] : []),
                        ]);
                      }}
                    />{" "}
                    {label}
                  </label>
                ))}
              </fieldset>
              {(["package", "file"] as const).map((kind) => (
                <label className="block" key={kind}>
                  {m[kind]}
                  <Input
                    className="block w-full min-w-0"
                    placeholder={kind === "package" ? "Prisma" : "src/app.ts"}
                    value={conditions.find((c) => c.kind === kind)?.values.join(",") ?? ""}
                    onChange={(e) =>
                      setConditions([
                        ...conditions.filter((c) => c.kind !== kind && c.kind !== "always"),
                        { kind, values: e.target.value.split(",") },
                      ])
                    }
                  />
                </label>
              ))}
            </fieldset>
            <fieldset className="space-y-2">
              <legend>{m.scope}</legend>
              <label className="block">
                <input
                  className="size-4 accent-primary focus-visible:outline-3 focus-visible:outline-offset-3 focus-visible:outline-ring"
                  type="radio"
                  name="skill-scope"
                  checked={scope === "all"}
                  onChange={() => setScope("all")}
                />{" "}
                {m.all}
              </label>
              <label className="block">
                <input
                  className="size-4 accent-primary focus-visible:outline-3 focus-visible:outline-offset-3 focus-visible:outline-ring"
                  type="radio"
                  name="skill-scope"
                  checked={scope === "chosen"}
                  onChange={() => setScope("chosen")}
                />{" "}
                {m.chosen}
              </label>
              {scope === "chosen" && (
                <div className="space-y-2">
                  {projects.map((p) => (
                    <label className="block" key={p.projectId}>
                      <Checkbox
                        checked={selectedProjects.includes(p.projectId)}
                        onChange={() => setProjects(toggle(selectedProjects, p.projectId))}
                      />{" "}
                      {p.name}
                    </label>
                  ))}
                  <fieldset>
                    <legend>{m.keep}</legend>
                    <label className="block">
                      <input
                        type="radio"
                        name="skill-place"
                        checked={place === "aegisflow"}
                        onChange={() => setPlace("aegisflow")}
                      />{" "}
                      {m.app}
                    </label>
                    <label className="block">
                      <input
                        type="radio"
                        name="skill-place"
                        checked={place === "repository"}
                        onChange={() => setPlace("repository")}
                      />{" "}
                      {m.repo}
                    </label>
                  </fieldset>
                  {place === "repository" &&
                    selectedProjects.map((id) => (
                      <label className="block" key={id}>
                        {m.folder} {projects.find((p) => p.projectId === id)?.name}
                        <Select
                          className="w-full"
                          value={paths[id] ?? ""}
                          onChange={(e) => setPaths({ ...paths, [id]: e.target.value })}
                        >
                          {(folders[id] ?? [{ path: "", label: m.root }]).map((f) => (
                            <option key={f.path} value={f.path}>
                              {f.path === "" ? m.root : f.label}
                            </option>
                          ))}
                        </Select>
                        {folderError && (
                          <span role="alert">
                            {m.folderError}{" "}
                            <Button variant="outline" onClick={() => setFolderRetry((n) => n + 1)}>
                              {m.retry}
                            </Button>
                          </span>
                        )}
                      </label>
                    ))}
                </div>
              )}
            </fieldset>
          </div>
        </div>
      </div>
      <div aria-live="polite">
        <strong>{m.preview}</strong>
        {latest && !preview ? (
          <p role="alert">{m.error}</p>
        ) : !preview ? (
          <p>{m.loading}</p>
        ) : (
          <>
            {preview.perStage.length > 0 &&
              preview.perStage.every((p) => p.leftOut.length === 0 && p.after < p.limit) && (
                <p>
                  {locale === "vi"
                    ? `Mỗi stage đang chọn còn chỗ, nhiều nhất ${Math.max(...preview.perStage.map((p) => p.after))}/${preview.perStage[0].limit} skill`
                    : `Selected stages have room, at most ${Math.max(...preview.perStage.map((p) => p.after))}/${preview.perStage[0].limit} skills`}
                </p>
              )}
            {preview.perStage.filter(nearLimit).map((p, i) => (
              <div key={i}>
                <p>
                  {stageLabel(p.stage, locale)}
                  {p.projectId
                    ? ` · ${projects.find((x) => x.projectId === p.projectId)?.name ?? m.none}`
                    : ""}
                  : {p.after}/{p.limit}
                </p>
                {p.leftOut.length > 0 && (
                  <p role="status">
                    {locale === "vi"
                      ? "Skill bị bỏ do vượt giới hạn"
                      : "Skills left out because the limit is exceeded"}
                    : {p.leftOut.join(", ")}
                  </p>
                )}
              </div>
            ))}
            {preview.blocked.map((code) => (
              <p key={code}>{m.blocked[code] ?? m.error}</p>
            ))}
            {selection.target.place === "repository" && (
              <p>
                {m.prs}: {preview.pullRequests}
              </p>
            )}
          </>
        )}
      </div>
      <div aria-live="polite">
        {result?.result === "added" && <p>{m.added}</p>}
        {result?.result === "draft" && (
          <p>
            {m.drafted}{" "}
            <Link className="underline" href="/workspace/agents">
              {m.review}
            </Link>
          </p>
        )}
        {result?.result === "proposal" && <p>{m.proposed}</p>}
        {result?.result === "pull_requests" && (
          <div>
            <strong>{m.prs}</strong>
            {result.items.map((item, i) => (
              <p key={i}>
                {projects.find((p) => p.projectId === item.projectId)?.name ?? m.none}:{" "}
                {item.state === "open"
                  ? locale === "vi"
                    ? "Đã mở"
                    : "Open"
                  : item.state === "queued"
                    ? locale === "vi"
                      ? "Đang chờ"
                      : "Queued"
                    : locale === "vi"
                      ? "Thất bại"
                      : "Failed"}{" "}
                {item.code &&
                  (searchWords[locale].codes[item.code as keyof typeof searchWords.en.codes] ??
                    m.failed)}{" "}
                {item.url?.startsWith("https://github.com/") && (
                  <a href={item.url} className="underline" target="_blank" rel="noreferrer">
                    {m.prs}
                  </a>
                )}
              </p>
            ))}
          </div>
        )}
        {submitError && !dialog && (
          <p role="alert">
            {searchWords[locale].codes[submitError as keyof typeof searchWords.en.codes] ?? m.failed}
          </p>
        )}
      </div>
      {!ticket.dangerous && !result && !canSubmit && (
        <p>
          {!selectedStages.length
            ? m.chooseStage
            : scope === "chosen" && !selectedProjects.length
              ? m.chooseProject
              : latest && !preview
                ? m.error
                : blockers?.length
                  ? (m.blocked[blockers[0]] ?? m.error)
                  : m.loading}
        </p>
      )}
      {!ticket.dangerous && !result && (
        <div className="flex flex-wrap gap-2">
          <Button disabled={!canSubmit} onClick={() => setDialog("add")}>
            {ticket.kind === "mcp" ? m.proposal : m.add}
          </Button>
          {ticket.kind !== "mcp" && (
            <Button variant="outline" disabled={!canSubmit} onClick={() => setDialog("draft")}>
              {m.draft}
            </Button>
          )}
        </div>
      )}
      <Dialog
        open={dialog !== null}
        onOpenChange={(open) => {
          if (!open && !busy) setDialog(null);
        }}
      >
        <DialogContent className="max-h-[90dvh] w-[calc(100vw-2rem)] space-y-4 overflow-y-auto wrap-anywhere">
          <DialogTitle>{dialog === "draft" ? m.confirmDraft : m.confirm}</DialogTitle>
          <DialogDescription>
            {m.noEvaluation} {selection.target.place === "repository" ? m.repoEffective : m.effective}
          </DialogDescription>
          <p>
            <strong>Skill:</strong> {candidate?.name ?? m.none}
          </p>
          <p>
            <strong>Stage:</strong> {selectedStages.map((s) => stageLabel(s, locale)).join(", ")}
          </p>
          <p>
            <strong>{m.scope}:</strong>{" "}
            {scope === "all"
              ? m.all
              : selectedProjects
                  .map((id) => projects.find((p) => p.projectId === id)?.name ?? m.none)
                  .join(", ")}
          </p>
          <p>
            <strong>{m.keep}:</strong>{" "}
            {selection.target.place === "repository"
              ? selection.target.projects
                  .map(
                    (p) =>
                      `${projects.find((x) => x.projectId === p.projectId)?.name ?? m.none}: ${p.folder || m.root}`,
                  )
                  .join(", ")
              : m.app}
          </p>
          {preview &&
            preview.perStage.filter(nearLimit).map((p, i) => (
              <p key={i}>
                {stageLabel(p.stage, locale)}
                {p.projectId ? ` · ${projects.find((x) => x.projectId === p.projectId)?.name ?? m.none}` : ""}
                : {p.after}/{p.limit}
                {p.leftOut.length > 0
                  ? ` · ${locale === "vi" ? "Skill bị bỏ do vượt giới hạn" : "Skills left out because the limit is exceeded"}: ${p.leftOut.join(", ")}`
                  : ""}
              </p>
            ))}
          {submitError && (
            <p role="alert">
              {searchWords[locale].codes[submitError as keyof typeof searchWords.en.codes] ?? m.failed}
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            <Button disabled={busy || !canSubmit} onClick={() => void submit()}>
              {dialog === "draft" ? m.save : m.submit}
            </Button>
            <Button variant="outline" disabled={busy} onClick={() => setDialog(null)}>
              {m.cancel}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </section>
  );
}
