"use client";
import { useEffect, useState } from "react";
import { Sha } from "@/components/sha";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { DeliveryView } from "@/lib/studio-client";
import { mergeReasonText, mergeStatusSentence } from "./merge-status";

const reasonSentences: Record<string, [string, string]> = {
  auth: [
    "Check the token's access and set it again with the admin command.",
    "Kiểm tra quyền của token rồi đặt lại bằng lệnh quản trị.",
  ],
  stale_revision: [
    "The base branch moved; a new plan is needed.",
    "Nhánh gốc đã thay đổi; cần một kế hoạch mới.",
  ],
  reconciliation_required: [
    "Someone else changed the branch or closed the pull request; look on GitHub, then retry.",
    "Có người khác đã đổi nhánh hoặc đóng pull request; hãy xem trên GitHub rồi thử lại.",
  ],
  timeout: ["The worker will try again.", "Worker sẽ thử lại."],
  security_blocked: [
    "Look at the security findings on this page, fix them, then try again.",
    "Xem các phát hiện bảo mật ở trang này, sửa rồi thử lại.",
  ],
  environment_missing: [
    "Add the missing tool to the sandbox image, then try again.",
    "Thêm công cụ còn thiếu vào ảnh sandbox rồi thử lại.",
  ],
  artifact_invalid: [
    "The evidence for this delivery is missing or unreadable; run the final checks again.",
    "Bằng chứng cho lần bàn giao này bị thiếu hoặc không đọc được; hãy chạy lại các bước kiểm cuối.",
  ],
};
export function reasonText(code: string, locale: "en" | "vi") {
  return (
    reasonSentences[code]?.[locale === "vi" ? 1 : 0] ??
    (locale === "vi" ? `Hãy xử lý mã ${code} rồi thử lại.` : `Resolve code ${code}, then retry.`)
  );
}
function operationText(state: DeliveryView["push"]["state"], vi: boolean) {
  const labels: Record<DeliveryView["push"]["state"], [string, string]> = {
    none: ["Not started", "Chưa bắt đầu"],
    intended: ["In progress", "Đang thực hiện"],
    confirmed: ["Done", "Đã xong"],
    failed: ["Failed", "Thất bại"],
    unknown: ["Unknown", "Chưa rõ"],
  };
  return labels[state][vi ? 1 : 0];
}
function dateText(value: string | null, locale: "en" | "vi") {
  return value
    ? new Intl.DateTimeFormat(locale === "vi" ? "vi-VN" : "en-US", {
        dateStyle: "medium",
        timeStyle: "short",
      }).format(new Date(value))
    : null;
}
export function DeliveryCard({
  requestId,
  revision,
  onAttention,
}: {
  requestId: string;
  revision: number;
  onAttention?: (failed: boolean) => void;
}) {
  const { client, projectId } = useStudio();
  const { locale } = useLocale();
  const vi = locale === "vi";
  const [saved, setSaved] = useState<{ scope: string; value: DeliveryView } | null>(null);
  const [settled, setSettled] = useState<{ key: string; error: boolean } | null>(null);
  const scope = `${projectId}/${requestId}`;
  const value = saved?.scope === scope ? saved.value : null;
  const key = `${scope}/${revision}`;
  useEffect(() => {
    if (!client) return;
    let live = true;
    void client.getDelivery(projectId, requestId).then(
      (next) => {
        if (live) {
          setSaved({ scope, value: next });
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
  }, [client, key, projectId, requestId, revision, scope]);
  const loading = settled?.key !== key;
  const error = !loading && settled?.error;
  useEffect(() => {
    onAttention?.(
      !!(
        !loading &&
        !error &&
        value &&
        (value.push.state === "failed" || value.pull.state === "failed" || value.close.state === "failed")
      ),
    );
  }, [loading, error, value, onAttention]);
  return (
    <section className="min-w-0 space-y-3 rounded-xl border border-border bg-card p-5 wrap-anywhere">
      <h2 className="text-xl font-semibold">{vi ? "Bàn giao" : "Delivery"}</h2>
      {loading && <p role="status">{vi ? "Đang tải bàn giao…" : "Loading delivery…"}</p>}
      {error && <p role="alert">{vi ? "Không tải được thông tin bàn giao." : "Could not load delivery."}</p>}
      {value && <DeliveryBody delivery={value} vi={vi} />}
    </section>
  );
}
function DeliveryBody({ delivery, vi }: { delivery: DeliveryView; vi: boolean }) {
  if (delivery.mode === "none")
    return <p>{vi ? "Chưa có gì được đẩy đi." : "Nothing has been pushed yet."}</p>;
  if (delivery.mode === "simulated")
    return (
      <div className="space-y-2">
        <p>
          <strong>{vi ? "Mô phỏng" : "Simulated"}</strong>.{" "}
          {vi ? "Không có gì được gửi tới GitHub." : "Nothing was sent to GitHub."}
        </p>
        <p role="status">{mergeStatusSentence(delivery.merge.state, vi ? "vi" : "en")}</p>
      </div>
    );
  const pushConfirmed = delivery.push.state === "confirmed";
  const pullConfirmed = delivery.pull.state === "confirmed";
  const reason = delivery.reason ? reasonText(delivery.reason, vi ? "vi" : "en") : null;
  return (
    <div className="space-y-3">
      {(delivery.push.state === "unknown" || delivery.pull.state === "unknown") && (
        <p>
          {vi
            ? "Phản hồi của GitHub đã thất lạc. Worker sẽ tự kiểm tra lại; đừng tự đẩy bằng tay."
            : "GitHub's answer was lost. The worker checks again by itself; don't push by hand."}
        </p>
      )}
      <p role="status">{mergeStatusSentence(delivery.merge.state, vi ? "vi" : "en")}</p>
      {delivery.mergeReasons.map((code) => (
        <p key={code}>{mergeReasonText(code, vi ? "vi" : "en")}</p>
      ))}
      {delivery.close.state === "intended" && (
        <p role="status">
          {vi
            ? "YuCrew đang đóng pull request trên GitHub."
            : "YuCrew is closing the pull request on GitHub."}
        </p>
      )}
      {delivery.close.state === "unknown" && (
        <p role="status">
          {vi ? "Chưa rõ kết quả đóng pull request." : "The pull request close result is not known yet."}
        </p>
      )}
      {delivery.close.state === "failed" && delivery.close.code && (
        <p role="alert">{mergeReasonText(delivery.close.code, vi ? "vi" : "en")}</p>
      )}
      {delivery.merge.state === "merged" && (
        <p>
          {delivery.merge.source === "aegisflow"
            ? vi
              ? "Được YuCrew hợp nhất."
              : "Merged by YuCrew."
            : vi
              ? "Được hợp nhất bên ngoài YuCrew."
              : "Merged outside YuCrew."}
        </p>
      )}
      {delivery.merge.verification === "external_unverified" && (
        <p role="alert">
          {vi
            ? "Cảnh báo: nội dung đã hợp nhất không phải nội dung đã được kiểm tra."
            : "Warning: the merged content was not the content that was checked."}
        </p>
      )}
      {delivery.carriedApprovals.map((approval, index) => (
        <p key={`${approval.gate}-${index}`}>
          {vi
            ? `Lượt duyệt ${approval.gate} vẫn còn hiệu lực; ${approval.changedFiles} tệp đã đổi trên nhánh đích.`
            : `The ${approval.gate} approval still counts; ${approval.changedFiles} files changed on the target branch.`}
        </p>
      ))}
      {pushConfirmed && !pullConfirmed && delivery.pull.state !== "unknown" && (
        <p>
          {vi
            ? "Nhánh đã được đẩy; pull request chưa được tạo."
            : delivery.pull.state === "intended"
              ? "The branch was pushed; the pull request is being created."
              : "The branch was pushed; the pull request wasn't created."}
        </p>
      )}
      {reason && <p>{reason}</p>}
      {delivery.push.previousHeadSha && delivery.push.state === "none" && (
        <p>
          {vi
            ? "Một commit trước đã được bàn giao, nhưng commit hiện tại thì chưa."
            : "An earlier commit was delivered, but the current one isn't."}
        </p>
      )}
      <dl className="grid gap-2 text-sm">
        <div>
          <dt className="text-muted-foreground">{vi ? "Kho" : "Repository"}</dt>
          <dd>{delivery.repository ?? (vi ? "Chưa có số liệu" : "No data")}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">{vi ? "Nhánh" : "Branch"}</dt>
          <dd>{delivery.branch ?? (vi ? "Chưa có số liệu" : "No data")}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Base</dt>
          <dd>
            <Sha value={delivery.baseSha} />
          </dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Head</dt>
          <dd>
            <Sha value={delivery.headSha} />
          </dd>
        </div>
        <div>
          <dt className="text-muted-foreground">{vi ? "Đẩy" : "Push"}</dt>
          <dd>{operationText(delivery.push.state, vi)}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Pull request</dt>
          <dd>{operationText(delivery.pull.state, vi)}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">{vi ? "Cập nhật lúc" : "Updated at"}</dt>
          <dd>
            {dateText(delivery.pull.settledAt ?? delivery.push.settledAt, vi ? "vi" : "en") ??
              (vi ? "Chưa có số liệu" : "No data")}
          </dd>
        </div>
      </dl>
      {delivery.number !== null && (
        <p>
          {delivery.url ? (
            <a className="text-link underline" href={delivery.url} target="_blank" rel="noopener noreferrer">
              {vi ? `Pull request nháp #${delivery.number}` : `Draft pull request #${delivery.number}`}
            </a>
          ) : (
            <>{vi ? `Pull request nháp #${delivery.number}` : `Draft pull request #${delivery.number}`}</>
          )}
        </p>
      )}
    </div>
  );
}
