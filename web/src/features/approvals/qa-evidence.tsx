"use client";
import { Button } from "@/components/ui/button";
import type { BrowserQa, Screenshot as Shot } from "@/generated/contracts";
import { Screenshot } from "@/components/screenshot";
import { comparisonName as name, parseComparisonKey } from "@/lib/comparison-key";
import { useLocale, useT } from "@/lib/i18n/provider";
import type { StudioClient } from "@/lib/studio-client";

type Props = { client: StudioClient | null; projectId: string; requestId: string };
function url(p: Props, sha: string) {
  return p.client?.screenshotUrl(p.projectId, p.requestId, sha) ?? null;
}
export function DesignGallery({
  shots,
  onComment,
  ...props
}: Props & { shots: Shot[]; onComment?(id: string): void }) {
  const t = useT();
  const groups = new Map<string, Shot[]>();
  shots.forEach((s) => {
    const p = parseComparisonKey(s.comparison_key);
    const k = p ? `${p.route} · ${p.state}` : s.comparison_key;
    groups.set(k, [...(groups.get(k) ?? []), s]);
  });
  return (
    <div className="space-y-4">
      {[...groups].map(([group, items], i) => (
        <details key={group} open={i < 3}>
          <summary className="mb-2 cursor-pointer font-medium break-words">{group}</summary>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            {items.map((s) => (
              <figure key={s.comparison_key} className="min-w-0">
                <Screenshot src={url(props, s.sha256)} sha256={s.sha256} comparisonKey={s.comparison_key} />
                <figcaption className="break-words">{name(s.comparison_key)}</figcaption>
                {onComment && (
                  <Button
                    variant="link"
                    type="button"
                    className="underline underline-offset-2"
                    aria-label={`${t("approvals.commentButton")} · ${name(s.comparison_key)}`}
                    onClick={() => onComment(s.comparison_key)}
                  >
                    {t("approvals.commentButton")}
                  </Button>
                )}
              </figure>
            ))}
          </div>
        </details>
      ))}
    </div>
  );
}
function sentence(code: string, vi: boolean) {
  const notes: Record<string, [string, string]> = {
    not_ready: ["Page is not ready.", "Trang chưa sẵn sàng."],
    baseline_missing_key: ["No approved image for this view.", "Không có ảnh đã duyệt cho màn này."],
    environment_differs: ["Environment differs.", "Môi trường khác nhau."],
    app: ["Application check", "Kiểm tra ứng dụng"],
    app_build_failed: ["The application did not build.", "Dựng ứng dụng thất bại."],
    app_exited: ["The application stopped right after starting.", "Ứng dụng dừng ngay sau khi chạy."],
    app_not_ready: ["The application did not answer in time.", "Ứng dụng không trả lời kịp."],
    environment: ["Environment check", "Kiểm tra môi trường"],
  };
  if (notes[code]) return notes[code][vi ? 1 : 0];
  const step = /^step_failed:(\d+)$/.exec(code);
  if (step) return vi ? `Bước ${step[1]} thất bại.` : `Step ${step[1]} failed.`;
  const criterion = /^(visit|baseline|behaviour|axe):(.+)$/.exec(code);
  if (criterion) {
    const labels: Record<string, [string, string]> = {
      visit: ["Visit", "Truy cập"],
      baseline: ["Baseline", "Ảnh chuẩn"],
      behaviour: ["Behaviour", "Hành vi"],
      axe: ["Accessibility rule", "Quy tắc trợ năng"],
    };
    return `${labels[criterion[1]][vi ? 1 : 0]}: ${name(criterion[2])}`;
  }
  return code;
}
function result(code: string, vi: boolean) {
  const labels: Record<string, [string, string]> = {
    pass: ["Passed", "Đạt"],
    fail: ["Failed", "Không đạt"],
    skip: ["Skipped", "Bỏ qua"],
    unverified: ["Unverified", "Chưa xác minh"],
  };
  return labels[code]?.[vi ? 1 : 0] ?? code;
}
function qaKeys(qa: BrowserQa) {
  const diffs = qa.visual_diff ?? [];
  const keys = [
    ...new Set([
      ...diffs.map((d) => d.comparison_key),
      ...qa.routes.map((r) => r.screenshot.comparison_key),
      ...qa.criteria.flatMap((c) => [
        ...(c.keys ?? []),
        ...(/^(visit|baseline):/.test(c.id) ? [c.id.slice(c.id.indexOf(":") + 1)] : []),
      ]),
    ]),
  ];
  return keys;
}
// Lỗi của trang hoặc tiêu chí phải lộ ra cả khi ảnh chưa được so.
function stateOf(qa: BrowserQa, key: string): "failed" | "missing" | "passed" {
  const diff = (qa.visual_diff ?? []).find((d) => d.comparison_key === key);
  const route = qa.routes.find((r) => r.screenshot.comparison_key === key);
  const criteria = qa.criteria.filter((c) => c.id.endsWith(`:${key}`) || c.keys?.includes(key));
  if (
    diff?.passed === false ||
    (!!route &&
      (route.axe.length > 0 || route.console_errors.length > 0 || route.request_errors.length > 0)) ||
    criteria.some((c) => c.result === "fail")
  )
    return "failed";
  return !diff || criteria.some((c) => c.result !== "pass") ? "missing" : "passed";
}
/** Màn không đạt, cộng tiêu chí chung (không thuộc màn nào) không đạt. */
export function qaFailures(qa: BrowserQa) {
  return (
    qaKeys(qa).filter((key) => stateOf(qa, key) === "failed").length +
    qa.criteria.filter((c) => c.result === "fail" && !/^(visit|baseline):/.test(c.id) && !c.keys?.length)
      .length
  );
}
export function QaEvidence({ qa, ...props }: Props & { qa: BrowserQa }) {
  const { locale } = useLocale();
  const vi = locale === "vi";
  const diffs = qa.visual_diff ?? [];
  const keys = qaKeys(qa);
  const viewState = (key: string) => stateOf(qa, key);
  const order = { failed: 0, missing: 1, passed: 2 };
  const stateText = {
    failed: vi ? "Không đạt" : "Failed",
    missing: vi ? "Chưa đủ bằng chứng" : "Evidence missing",
    passed: vi ? "Đạt" : "Passed",
  };
  keys.sort((a, b) => order[viewState(a)] - order[viewState(b)]);
  return (
    <div className="space-y-4">
      {keys.map((key) => {
        const diff = diffs.find((d) => d.comparison_key === key);
        const route = qa.routes.find((r) => r.screenshot.comparison_key === key);
        const criteria = qa.criteria.filter((c) => c.id.endsWith(`:${key}`) || c.keys?.includes(key));
        return (
          <details key={key} open={viewState(key) !== "passed"}>
            <summary className="cursor-pointer break-words font-medium">
              {name(key)} · {stateText[viewState(key)]}
            </summary>
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              {[
                [vi ? "Ảnh đã duyệt" : "Approved image", diff?.expected_sha256],
                [vi ? "Ảnh hiện tại" : "Current image", diff?.actual_sha256 ?? route?.screenshot.sha256],
              ].map(([label, sha]) => (
                <figure key={label}>
                  <figcaption>{label}</figcaption>
                  {sha ? (
                    <Screenshot src={url(props, sha)} sha256={sha} comparisonKey={key} />
                  ) : (
                    <p>{vi ? "Không có ảnh" : "No image"}</p>
                  )}
                </figure>
              ))}
            </div>
            {diff ? (
              <p>
                {new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 2 }).format(
                  diff.ratio,
                )}{" "}
                ·{" "}
                {diff.different != null && diff.allowed != null ? (
                  `${diff.different} / ${diff.allowed} ${vi ? "pixel cho phép" : "pixels allowed"}`
                ) : (
                  <span>{vi ? "Chưa báo cáo ngưỡng" : "Threshold not reported"}</span>
                )}
              </p>
            ) : (
              <p>
                {criteria.some((c) => c.note === "environment_differs")
                  ? vi
                    ? "Môi trường khác nhau"
                    : "Environment differs"
                  : !route
                    ? vi
                      ? "Chưa chụp"
                      : "Not captured"
                    : vi
                      ? "Không có ảnh đã duyệt"
                      : "No approved image"}
              </p>
            )}
            {route && (
              <ul>
                {[
                  ...route.console_errors,
                  ...route.request_errors,
                  ...route.axe.map((a) => `${a.rule} · ${a.target}`),
                ].map((v, i) => (
                  <li key={i} className="break-all">
                    {v}
                  </li>
                ))}
              </ul>
            )}
            <ul>
              {criteria.map((c) => (
                <li key={c.id}>
                  {sentence(c.id, vi)} · {result(c.result, vi)} · {sentence(c.note, vi)}
                </li>
              ))}
            </ul>
          </details>
        );
      })}
      {qa.criteria
        .filter((c) => !/^(visit|baseline):/.test(c.id) && !c.keys?.length)
        .map((c) => (
          <div key={c.id}>
            <p>
              {sentence(c.id, vi)} · {result(c.result, vi)} · {sentence(c.note.split("\n", 1)[0], vi)}
            </p>
            {c.note.includes("\n") && (
              <pre className="mt-2 max-h-64 overflow-auto rounded-md bg-code p-3 text-xs whitespace-pre-wrap [overflow-wrap:anywhere]">
                {c.note.slice(c.note.indexOf("\n") + 1)}
              </pre>
            )}
          </div>
        ))}
    </div>
  );
}
