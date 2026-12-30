"use client";
import { Table, TableRow, TableHead, TableCell } from "@/components/ui/table";
import { Button, buttonVariants } from "@/components/ui/button";
import Link from "next/link";
import { AskButton } from "@/features/ask-manager/ask-button";
import type { SystemHealth } from "@/lib/agent-management";
import { en as overviewEn, vi as overviewVi } from "@/features/overview/messages";
import { healthReason } from "./health-messages";

type Locale = "en" | "vi";
const text = {
  en: {
    status: "System status",
    group: "Group",
    state: "Status",
    reason: "Reason",
    checked: "Checked",
    action: "Action",
    scope: "Project counts include only projects you can open.",
    decisions: "Recent decisions",
    time: "Time",
    request: "Request",
    decision: "Decision",
    trace: "Open Run Trace",
    requestTrace: "Open request",
    limits: "Limits",
    view: "View only",
    projectTokens: "Tokens per project per day",
    globalTokens: "Tokens per day, all projects",
    slots: "Stages at the same time",
    fixes: "Fix rounds",
    quota: "Out of quota",
    cost: "Change token limits in Cost",
    pause: "Pause all in Requests",
    noLimit: "No limit",
    empty: "Nothing to show.",
    warn: "warns at",
    tests: "after failed tests",
    review: "after review",
    minutes: "minutes",
    first: "first retry after",
    then: "then every",
    open: "Open",
    loading: "Loading system status…",
    error: "Could not load system status.",
    retry: "Retry system status",
    stale: "Showing the last answer; it may be old.",
  },
  vi: {
    status: "Tình trạng hệ thống",
    group: "Nhóm",
    state: "Trạng thái",
    reason: "Lý do",
    checked: "Kiểm lúc",
    action: "Thao tác",
    scope: "Số liệu project chỉ tính các project bạn có quyền mở.",
    decisions: "Quyết định gần đây",
    time: "Lúc",
    request: "Yêu cầu",
    decision: "Quyết định",
    trace: "Mở Run Trace",
    requestTrace: "Mở yêu cầu",
    limits: "Giới hạn",
    view: "Chỉ xem",
    projectTokens: "Token mỗi project mỗi ngày",
    globalTokens: "Token mỗi ngày, mọi project",
    slots: "Số stage chạy cùng lúc",
    fixes: "Số lượt sửa",
    quota: "Hết quota",
    cost: "Đổi hạn mức token ở Cost",
    pause: "Dừng tất cả ở Requests",
    noLimit: "Không có hạn mức",
    empty: "Không có mục nào.",
    warn: "cảnh báo ở",
    tests: "sau khi test hỏng",
    review: "sau rà soát",
    minutes: "phút",
    first: "thử lại đầu tiên sau",
    then: "sau đó mỗi",
    open: "Mở",
    loading: "Đang tải tình trạng hệ thống…",
    error: "Không tải được tình trạng hệ thống.",
    retry: "Tải lại tình trạng hệ thống",
    stale: "Đang hiện kết quả trước, có thể đã cũ.",
  },
};
const names = {
  workflow: ["Workflow", "Workflow"],
  approvals: ["Approvals", "Phê duyệt"],
  rules_skills: ["Rules and skills", "Rule và skill"],
  evaluation: ["Evaluations", "Đánh giá"],
  knowledge: ["Knowledge", "Kiến thức"],
  quality: ["Quality checks", "Cổng kiểm tra"],
  cli: ["Accounts & models", "Tài khoản và model"],
  cost: ["Cost", "Chi phí"],
  sandbox: ["Sandbox", "Sandbox"],
  github: ["GitHub", "GitHub"],
  templates: ["Templates", "Template"],
};
const pages: Record<string, [string, string]> = {
  "/runs": ["Runs & traces", "Runs & traces"],
  "/approvals": ["Approvals", "Phê duyệt"],
  "/workspace/agents": ["Agent Registry", "Agent Registry"],
  "/evaluations": ["Evaluations", "Đánh giá"],
  "/knowledge": ["Knowledge", "Kiến thức"],
  "/admin/guardrails": ["Guardrails", "Guardrails"],
  "/workspace/runtime": ["Accounts & models", "Tài khoản và model"],
  "/cost": ["Cost", "Chi phí"],
  "/workspace/repositories": ["Repositories", "Repositories"],
};
const states = {
  down: ["Down", "Ngừng", "bg-danger-surface text-danger"],
  attention: ["Needs attention", "Cần xem", "bg-warning-surface text-warning"],
  no_data: ["No data", "Chưa có số liệu", "bg-muted text-muted-foreground"],
  ok: ["OK", "OK", "bg-success-surface text-success"],
};
const order = ["down", "attention", "no_data", "ok"] as const;
const card = "space-y-3 rounded-lg border border-border bg-card p-4";
const secondary = buttonVariants({ variant: "outline", size: "sm" });
function Badge({ state, locale }: { state: keyof typeof states; locale: Locale }) {
  const s = states[state];
  return (
    <span className={`inline-flex rounded border border-border px-2 py-1 text-xs ${s[2]}`}>
      {s[locale === "en" ? 0 : 1]}
    </span>
  );
}
function StatusTable({
  label,
  headers,
  children,
}: {
  label: string;
  headers: string[];
  children: React.ReactNode;
}) {
  return (
    <div role="region" tabIndex={0} aria-label={label} className="min-w-0 overflow-x-auto">
      <Table stacked aria-label={label} className="w-full text-left text-sm">
        <thead role="rowgroup">
          <TableRow className="h-auto border-b-0">
            {headers.map((h) => (
              <TableHead className="p-3" key={h} scope="col">
                {h}
              </TableHead>
            ))}
          </TableRow>
        </thead>
        <tbody role="rowgroup">{children}</tbody>
      </Table>
    </div>
  );
}
export function formatProjectLimit(min: number | null, max: number | null, locale: Locale) {
  if (min === null && max === null) return text[locale].noLimit;
  if (min === null || max === null)
    return `${min?.toLocaleString(locale) ?? text[locale].noLimit} – ${max?.toLocaleString(locale) ?? text[locale].noLimit}`;
  return min === max
    ? min.toLocaleString(locale)
    : `${min.toLocaleString(locale)} – ${max.toLocaleString(locale)}`;
}
export function SystemStatus({
  data,
  locale,
  state,
  retry,
}: {
  data: SystemHealth | null;
  locale: Locale;
  state: "loading" | "ready" | "error";
  retry: () => void;
}) {
  const m = text[locale];
  const index = locale === "en" ? 0 : 1;
  const checkedAt = (value: string) => {
    const date = new Date(value);
    const today = new Date();
    return date.toLocaleDateString(locale) === today.toLocaleDateString(locale)
      ? date.toLocaleTimeString(locale, { hour: "numeric", minute: "2-digit" })
      : date.toLocaleString(locale);
  };
  return (
    <section className={card}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-semibold">{m.status}</h2>
        {data && (
          <div className="flex flex-wrap gap-2">
            {order.map((s) => (
              <span key={s}>
                <Badge state={s} locale={locale} /> {data.groups.filter((g) => g.state === s).length}
              </span>
            ))}
          </div>
        )}
      </div>
      {state === "loading" && <p>{m.loading}</p>}
      {state === "error" && (
        <div role="alert">
          {m.error} {data && m.stale}{" "}
          <Button variant="outline" size="sm" onClick={retry}>
            {m.retry}
          </Button>
        </div>
      )}
      {data && (
        <>
          <p className="text-sm text-muted-foreground">{m.scope}</p>
          <StatusTable label={m.status} headers={[m.group, m.state, m.reason, m.checked, m.action]}>
            {[...data.groups]
              .sort((a, b) => order.indexOf(a.state) - order.indexOf(b.state))
              .map((g) => (
                <TableRow className="h-auto border-b-0 border-t border-border" key={g.id}>
                  <TableCell className="p-3 font-semibold">{names[g.id][index]}</TableCell>
                  <TableCell label={m.state} className="p-3">
                    <Badge state={g.state} locale={locale} />
                  </TableCell>
                  <TableCell label={m.reason} className="p-3">
                    {healthReason(locale, g.id, g.reasonCode, g.params)}
                  </TableCell>
                  <TableCell label={m.checked} className="p-3">
                    {checkedAt(g.checkedAt)}
                  </TableCell>
                  <TableCell label={m.action} className="p-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <Link className={`${secondary} whitespace-nowrap`} href={g.target}>
                        {m.open} {pages[g.target]?.[index] ?? g.target}
                      </Link>
                      {(g.state === "down" || g.state === "attention") && (
                        <AskButton locale={locale} action="error" name={names[g.id][index]} />
                      )}
                    </div>
                  </TableCell>
                </TableRow>
              ))}
          </StatusTable>
        </>
      )}
    </section>
  );
}
export function HealthDetails({ data, locale }: { data: SystemHealth | null; locale: Locale }) {
  const m = text[locale];
  if (!data) return null;
  const l = data.limits;
  const overview = locale === "en" ? overviewEn : overviewVi;
  const translated = (prefix: string, code: string) => {
    const key = `overview.${prefix}.${code}`;
    const value = (overview as Record<string, unknown>)[key];
    return typeof value === "string" ? value : code;
  };
  const decisionReason = (code: string, action: string) => {
    const reason = translated("decision", code);
    return reason === code ? translated("action", action) : reason;
  };
  return (
    <>
      <section className={card}>
        <h2 className="text-lg font-semibold">{m.decisions}</h2>
        {data.decisions.length ? (
          <StatusTable label={m.decisions} headers={[m.time, m.request, m.decision, m.reason, m.action]}>
            {data.decisions.slice(0, 5).map((d, i) => (
              <TableRow className="h-auto border-b-0 border-t border-border" key={`${d.at}:${i}`}>
                <TableCell className="p-3">{new Date(d.at).toLocaleString(locale)}</TableCell>
                <TableCell label={m.request} className="p-3">
                  {d.projectName} · {d.requestKey}
                </TableCell>
                <TableCell label={m.decision} className="p-3">
                  {translated("decisionTitle", d.code)}
                </TableCell>
                <TableCell label={m.reason} className="p-3">
                  {decisionReason(d.code, d.action)}
                </TableCell>
                <TableCell label={m.action} className="p-3">
                  <Link
                    className={`${secondary} whitespace-nowrap`}
                    href={`/${d.stageRunId ? "runs" : "requests"}/${encodeURIComponent(d.requestKey)}?project=${encodeURIComponent(d.projectId)}`}
                  >
                    {d.stageRunId ? m.trace : m.requestTrace}
                  </Link>
                </TableCell>
              </TableRow>
            ))}
          </StatusTable>
        ) : (
          <p>{m.empty}</p>
        )}
      </section>
      <section className={card}>
        <div className="flex justify-between">
          <h2 className="text-lg font-semibold">{m.limits}</h2>
          <span className="rounded border border-border px-2 py-1 text-xs">{m.view}</span>
        </div>
        <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {[
            [m.projectTokens, formatProjectLimit(l.projectDayTokensMin, l.projectDayTokensMax, locale)],
            [
              m.globalTokens,
              `${l.globalDayTokens?.toLocaleString(locale) ?? m.noLimit}, ${m.warn} ${l.warningPercent}%`,
            ],
            [m.slots, String(l.sandboxSlots)],
            [m.fixes, `${l.fixRoundsAfterTests} ${m.tests}, ${l.fixRoundsAfterReview} ${m.review}`],
            [
              m.quota,
              `${m.first} ${l.quotaFirstWaitMinutes} ${m.minutes}, ${m.then} ${l.quotaRetryWaitMinutes} ${m.minutes}`,
            ],
          ].map(([label, value]) => (
            <div key={label}>
              <dt className="text-sm text-muted-foreground">{label}</dt>
              <dd className="font-medium">{value}</dd>
            </div>
          ))}
        </dl>
        <div className="flex flex-wrap gap-4">
          <Link className={secondary} href="/cost">
            {m.cost}
          </Link>
          <Link className={secondary} href="/requests">
            {m.pause}
          </Link>
        </div>
      </section>
    </>
  );
}
