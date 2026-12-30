"use client";
import { useState } from "react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import type { ManagerFix, ManagerWork } from "@/lib/manager-work";
import { useLocale, useT } from "@/lib/i18n/provider";
import { StatusBadge } from "@/components/status-badge";
import { formatDateTime } from "@/lib/format";
import { en as runMessages } from "./messages";
import { stageLabel } from "@/lib/registry";

const actions = {
  retry_with_guidance: ["Retry with guidance", "Chạy lại với chỉ dẫn"],
  stronger_model: ["Use a stronger model", "Dùng model mạnh hơn"],
  other_cli: ["Use another CLI", "Dùng CLI khác"],
  back_to_task: ["Return to task", "Quay lại task"],
  split_tasks: ["Split tasks", "Chia task"],
  prepare_environment: ["Prepare the environment", "Chuẩn bị môi trường"],
  rerun_check: ["Run the check again", "Chạy lại kiểm tra"],
  wait_and_check: ["Wait and check", "Chờ và kiểm tra"],
  ask_owner: ["Ask you", "Hỏi bạn"],
} as const;
const states = {
  fixing: ["Fixing", "Đang sửa"],
  resolved: ["Resolved", "Đã qua"],
  asking: ["Waiting for you", "Chờ bạn trả lời"],
  stopped: ["Stopped", "Đã dừng"],
} as const;
export function ManagerWorkPanel({
  work,
  currentLink,
}: {
  work: ManagerWork;
  currentLink?: (current: NonNullable<ManagerFix["current"]>) => { href: string; select(): void } | null;
}) {
  const { locale } = useLocale();
  const t = useT();
  const [older, setOlder] = useState(false);
  const l = (en: string, vi: string) => (locale === "vi" ? vi : en);
  if (!work.enabled)
    return (
      <section className="space-y-3 rounded-xl border border-border bg-card p-5">
        <h2 className="text-lg font-semibold">{l("What the Manager did", "Manager đã làm gì")}</h2>
        <p>
          {l(
            "The Manager is not allowed to fix errors on its own. The app only retries by the old rules, then waits for you.",
            "Manager tự sửa lỗi đang tắt. App chỉ chạy lại theo luật cũ; hết lượt thì chờ bạn.",
          )}{" "}
          <Link className="text-link underline" href="/admin/settings">
            {l("Turn it on in Settings", "Bật trong Cài đặt")}
          </Link>
        </p>
      </section>
    );

  return (
    <section className="min-w-0 space-y-4 rounded-xl border border-border bg-card p-5 [overflow-wrap:anywhere]">
      <h2 className="text-lg font-semibold">{l("What the Manager did", "Manager đã làm gì")}</h2>
      {!work.fixes.length ? (
        <p>{l("Nothing has happened yet.", "Chưa có việc gì xảy ra.")}</p>
      ) : (
        <>
          <p>{l(`${work.used} of ${work.limit} fixes`, `${work.used}/${work.limit} lần xử lý`)}</p>
          <ol className="space-y-4">
            {(older ? work.fixes : work.fixes.slice(0, 3)).map((fix) => (
              <li key={fix.id} className="min-w-0 space-y-2 break-words rounded-lg border border-border p-4">
                <p>
                  <time dateTime={fix.at}>
                    {formatDateTime(fix.at, locale, Intl.DateTimeFormat().resolvedOptions().timeZone)}
                  </time>{" "}
                  · {fix.taskKey ?? t("runs.request")} ·{" "}
                  {fix.stageId ? stageLabel(fix.stageId, locale) : l("No data", "Chưa có số liệu")}
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  <strong>
                    {Object.hasOwn(runMessages, `runs.error.${fix.errorKind}`)
                      ? t(`runs.error.${fix.errorKind}` as Parameters<typeof t>[0])
                      : l(`The step failed (${fix.errorKind})`, `Bước này thất bại (${fix.errorKind})`)}
                  </strong>
                  <StatusBadge
                    code={
                      {
                        fixing: "running",
                        resolved: "succeeded",
                        asking: "waiting_answer",
                        stopped: "paused",
                      }[fix.state]
                    }
                    label={states[fix.state][locale === "vi" ? 1 : 0]}
                  />
                </div>
                {fix.cause && (
                  <p>
                    {l("Cause", "Nguyên nhân")}: {fix.cause}
                  </p>
                )}
                <p>
                  {l("Action", "Cách xử lý")}: {actions[fix.action][locale === "vi" ? 1 : 0]}
                  {fix.action === "back_to_task" && fix.targetTaskKey ? ` ${fix.targetTaskKey}` : ""}.
                </p>
                {fix.guidance && <p>{fix.guidance}</p>}
                {fix.current &&
                  (() => {
                    const link = currentLink?.(fix.current);
                    return link ? (
                      <a
                        className="text-link underline"
                        href={link.href}
                        onClick={(event) => {
                          if (
                            event.button === 0 &&
                            !event.metaKey &&
                            !event.ctrlKey &&
                            !event.shiftKey &&
                            !event.altKey
                          ) {
                            event.preventDefault();
                            link.select();
                          }
                        }}
                      >
                        {stageLabel(fix.current!.stageId, locale)} ·{" "}
                        {fix.current!.taskKey ?? t("runs.request")}
                      </a>
                    ) : (
                      <p>
                        {stageLabel(fix.current!.stageId, locale)} ·{" "}
                        {fix.current!.taskKey ?? t("runs.request")}
                      </p>
                    );
                  })()}
                <details>
                  <summary className="cursor-pointer text-link focus-visible:outline-3 focus-visible:outline-offset-3 focus-visible:outline-ring">
                    {l("Evidence", "Bằng chứng")}
                  </summary>
                  {fix.evidence.map((item, index) => (
                    <p key={index}>
                      {item.path}
                      {item.line !== null && `:${item.line}`} {item.text}
                    </p>
                  ))}
                  <p>
                    {fix.source === "rule"
                      ? l(
                          "Handled by a fixed rule, no AI, not counted.",
                          "Xử lý bằng luật có sẵn, không dùng AI, không tính vào số lần.",
                        )
                      : `${l("Diagnosed with", "Chẩn đoán bằng")} ${fix.account?.label ?? fix.account?.cli ?? l("No data", "Chưa có số liệu")} · ${fix.account?.model ?? l("No data", "Chưa có số liệu")} · ${fix.tokens === null ? l("No data", "Chưa có số liệu") : new Intl.NumberFormat(locale).format(fix.tokens)} ${l("tokens", "token")}`}
                  </p>
                </details>
              </li>
            ))}
          </ol>
          {work.fixes.length > 3 && (
            <Button variant="outline" aria-expanded={older} onClick={() => setOlder(!older)}>
              {older ? l("Show fewer", "Thu gọn") : l("Show older fixes", "Xem các lần trước")}
            </Button>
          )}
        </>
      )}
    </section>
  );
}
