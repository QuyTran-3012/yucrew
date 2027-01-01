"use client";
import { useEffect, useState, type ReactNode } from "react";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { TestReportView } from "@/lib/studio-client";
import { ImpactReport } from "./impact-report";

const reasons: Record<string, [string, string]> = {
  stale_head: [
    "Run the checks again on the current commit",
    "Chạy lại các bước kiểm tra trên commit hiện tại",
  ],
  verify_failed: ["Fix the failing checks and run them again", "Sửa các bước kiểm tra thất bại và chạy lại"],
  no_tests: ["Run the required suites with test cases", "Chạy các bộ kiểm thử bắt buộc có ca kiểm thử"],
  suite_missing: ["Run the missing required suites", "Chạy các bộ kiểm thử bắt buộc còn thiếu"],
  tests_dropped: [
    "Restore the missing test cases and run again",
    "Khôi phục các ca kiểm thử bị thiếu và chạy lại",
  ],
  criteria_missing: [
    "Provide evidence for the missing criteria",
    "Bổ sung bằng chứng cho các tiêu chí còn thiếu",
  ],
  security_open: ["Fix the security findings and scan again", "Sửa các phát hiện bảo mật và quét lại"],
  review_changes: ["Address the review and request approval", "Sửa theo đánh giá và yêu cầu duyệt lại"],
  review_invalid: ["Correct the review and submit it again", "Sửa bản đánh giá và gửi lại"],
};
export function reasonText(code: string, locale: "en" | "vi") {
  return (
    reasons[code]?.[locale === "vi" ? 1 : 0] ??
    (locale === "vi"
      ? `Có một điều kiện chưa đạt, xem chi tiết lượt chạy (mã ${code})`
      : `A condition isn't met; see the run details (code ${code})`)
  );
}
const severities = ["critical", "high", "medium", "low", "info"];
function bySeverity(findings: TestReportView["findings"]) {
  const rank = (value: string) =>
    (severities.indexOf(value) + severities.length + 1) % (severities.length + 1);
  return [...findings].sort((a, b) => rank(a.severity) - rank(b.severity));
}
function List({ items, more }: { items: ReactNode[]; more: string }) {
  return (
    <>
      <ul className="list-inside list-disc space-y-2">{items.slice(0, 10)}</ul>
      {items.length > 10 && (
        <details>
          <summary className="cursor-pointer">
            {more} ({items.length - 10})
          </summary>
          <ul className="list-inside list-disc space-y-2">{items.slice(10)}</ul>
        </details>
      )}
    </>
  );
}
export function TestReport({
  requestId,
  revision,
  status,
  onAttention,
  question,
  questionTaskKey,
  questionAnswered,
  onQuestionInImpact,
}: {
  requestId: string;
  revision: number;
  status?: string;
  onAttention?: (failed: boolean) => void;
  question?: ReactNode;
  questionTaskKey?: string | null;
  questionAnswered?: boolean;
  onQuestionInImpact?: (shown: boolean) => void;
}) {
  const { client, projectId } = useStudio();
  const { locale } = useLocale();
  const vi = locale === "vi";
  const [saved, setReport] = useState<{ scope: string; value: TestReportView } | null>(null);
  const scope = `${projectId}/${requestId}`;
  const report = saved?.scope === scope ? saved.value : null;
  const [settled, setSettled] = useState<{ key: string; error: boolean } | null>(null);
  const key = `${projectId}/${requestId}/${revision}`;
  useEffect(() => {
    if (!client) return;
    let live = true;
    void client.testReport(projectId, requestId).then(
      (value) => {
        if (live) {
          setReport({ scope, value });
          setSettled({ key, error: false });
        }
      },
      () => {
        if (live) setSettled({ key, error: true });
      },
    );
    return () => {
      live = false;
    };
  }, [client, projectId, requestId, revision, key, scope]);
  const loading = settled?.key !== key;
  const error = !loading && settled?.error;
  useEffect(() => {
    onAttention?.(
      !!(
        !loading &&
        !error &&
        report &&
        (report.suites.some((suite) => suite.failed > 0) ||
          report.criteria.some((criterion) => criterion.result === "fail"))
      ),
    );
  }, [loading, error, report, onAttention]);
  const questionInImpact =
    !!question &&
    !!report?.impacts.some(
      (impact) =>
        impact.taskKey === questionTaskKey &&
        impact.current.places.some((place) => place.state === "broken" && place.action === "ask_owner"),
    );
  useEffect(() => {
    onQuestionInImpact?.(questionInImpact);
  }, [questionInImpact, onQuestionInImpact]);
  const more = vi ? "Xem thêm" : "Show more";
  const noData = vi ? "Chưa có số liệu" : "No data";
  return (
    <section className="min-w-0 space-y-3 rounded-xl border border-border bg-card p-5 wrap-anywhere">
      <h2 className="text-xl font-semibold">{vi ? "Báo cáo kiểm thử" : "Test report"}</h2>
      {loading && <p role="status">{vi ? "Đang tải báo cáo…" : "Loading report…"}</p>}
      {error && <p role="alert">{vi ? "Không tải được báo cáo." : "Could not load the report."}</p>}
      {report && (
        <>
          <p>
            {report.state === "sealed"
              ? vi
                ? "Mọi yêu cầu bắt buộc đã được chứng minh."
                : "Everything required is proven."
              : report.state === "refused"
                ? vi
                  ? "Cần bổ sung các mục sau trước khi mở pull request."
                  : "Complete the following before opening a pull request."
                : status === "failed" || status === "cancelled" || status === "blocked"
                  ? vi
                    ? `Kiểm tra đã dừng trước khi có kết luận vì request ${status === "failed" ? "thất bại" : status === "cancelled" ? "đã bị hủy" : "bị chặn"}.`
                    : `Checks stopped before a conclusion because the request ${status === "failed" ? "failed" : status === "cancelled" ? "was cancelled" : "is blocked"}.`
                  : report.suites.length || report.scanned
                    ? vi
                      ? "Đang kiểm tra, chưa đủ kết quả để kết luận."
                      : "Checks are under way; there is no conclusion yet."
                    : vi
                      ? "Các bước kiểm tra chưa chạy."
                      : "Checks haven't run yet."}
          </p>
          {report.state === "refused" && (
            <List
              more={more}
              items={report.reasons.map((reason, i) => (
                <li key={i}>
                  {reasonText(reason.code, locale)}
                  {reason.items.length ? `: ${reason.items.slice(0, 10).join(", ")}` : ""}.
                  {reason.items.length > 10 && (
                    <details>
                      <summary className="cursor-pointer">
                        {more} ({reason.items.length - 10})
                      </summary>
                      <ul className="list-inside list-disc">
                        {reason.items.slice(10).map((item, j) => (
                          <li key={j}>{item}</li>
                        ))}
                      </ul>
                    </details>
                  )}
                </li>
              ))}
            />
          )}
          <ImpactReport
            impacts={report.impacts}
            truncated={report.impactsTruncated}
            locale={locale}
            question={question}
            questionTaskKey={questionTaskKey}
            questionAnswered={questionAnswered}
          />
          <h3 className="font-semibold">{vi ? "Tiêu chí" : "Criteria"}</h3>
          {report.criteria.length ? (
            <List
              more={more}
              items={report.criteria.map((c, i) => (
                <li key={i}>
                  {c.text} ·{" "}
                  {c.result === "pass"
                    ? vi
                      ? "Đạt"
                      : "Passed"
                    : c.result === "fail"
                      ? vi
                        ? "Không đạt"
                        : "Failed"
                      : vi
                        ? "Chưa chứng minh"
                        : "Not proven"}{" "}
                  · {c.required ? (vi ? "Bắt buộc" : "Required") : vi ? "Không bắt buộc" : "Optional"} ·{" "}
                  {vi ? "Kiểm thử" : "Test"}: {c.suite && c.testId ? `${c.suite} / ${c.testId}` : noData}
                </li>
              ))}
            />
          ) : (
            <p>{noData}</p>
          )}
          <h3 className="font-semibold">{vi ? "Bộ kiểm thử" : "Test suites"}</h3>
          {report.suites.length ? (
            <List
              more={more}
              items={report.suites.map((s, i) => (
                <li key={i}>
                  {s.id}: {vi ? "Đã chạy" : "Run"} {s.executed}, {vi ? "đạt" : "passed"} {s.passed},{" "}
                  {vi ? "không đạt" : "failed"} {s.failed}, {vi ? "bỏ qua" : "skipped"} {s.skipped}.{" "}
                  {s.executed === 0 && (vi ? "Không có ca kiểm thử." : "No test cases.")}{" "}
                  {s.previousExecuted !== null &&
                    s.executed < s.previousExecuted &&
                    `${vi ? "chạy ít hơn lần trước" : "fewer cases than before"} (${s.previousExecuted} → ${s.executed})`}
                </li>
              ))}
            />
          ) : (
            <p>{noData}</p>
          )}
          <h3 className="font-semibold">{vi ? "Bảo mật" : "Security"}</h3>
          {!report.scanned ? (
            <p>{vi ? "Chưa quét." : "Not scanned."}</p>
          ) : !report.findings.length ? (
            <p>{vi ? "Không có phát hiện." : "No findings."}</p>
          ) : (
            <List
              more={more}
              items={bySeverity(report.findings).map((f, i) => (
                <li key={i}>
                  {(vi
                    ? (
                        {
                          info: "Thông tin",
                          low: "Thấp",
                          medium: "Trung bình",
                          high: "Cao",
                          critical: "Nghiêm trọng",
                        } as Record<string, string>
                      )[f.severity]
                    : null) ?? f.severity}{" "}
                  · {f.rule} · {f.file}:{f.line} ·{" "}
                  {(vi
                    ? (
                        {
                          open: "Chưa xử lý",
                          resolved: "Đã xử lý",
                          false_positive: "Báo nhầm",
                          accepted: "Đã chấp nhận",
                        } as Record<string, string>
                      )[f.status]
                    : null) ?? f.status}
                </li>
              ))}
            />
          )}
          {report.truncated && (
            <p>{vi ? "Báo cáo chỉ hiển thị một phần kết quả." : "The report shows only some results."}</p>
          )}
        </>
      )}
    </section>
  );
}
