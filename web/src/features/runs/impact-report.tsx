import type { ReactNode } from "react";
import type { TestReportView } from "@/lib/studio-client";
import { impactReason } from "./impact-reasons";

type Impact = TestReportView["impacts"][number];
type Place = Impact["current"]["places"][number];

function PlaceList({
  places,
  previous,
  currentReturned,
  previousReturned,
  locale,
}: {
  places: Place[];
  previous: Impact["previous"];
  currentReturned: boolean;
  previousReturned: boolean;
  locale: "en" | "vi";
}) {
  const vi = locale === "vi";
  const [first, rest] = [places.slice(0, 10), places.slice(10)];
  function rows(items: Place[], offset: number) {
    return items.map((place, i) => {
      const old = previous?.places.find(
        (p) =>
          p.path === place.path && p.line === place.line && p.name === place.name && p.state === "broken",
      );
      const state =
        place.action === "ask_owner" && place.state === "broken"
          ? vi
            ? "Ngoài file đã duyệt"
            : "Outside approved files"
          : old && previousReturned && place.state === "fixed"
            ? vi
              ? "Đã sửa sau khi trả lại"
              : "Fixed after being sent back"
            : old && (place.state === "fixed" || place.state === "checked")
              ? vi
                ? "Trước đó còn lỗi, nay đã kiểm"
                : "Previously broken, now checked"
              : currentReturned && place.state === "broken" && place.action === "repair"
                ? vi
                  ? "Còn phải sửa · đã trả lại cho agent"
                  : "Still to fix · sent back to the agent"
                : {
                    fixed: vi ? "Đã sửa" : "Fixed",
                    checked: vi ? "Đã kiểm, không cần sửa" : "Checked, no change needed",
                    broken: vi ? "Còn phải sửa" : "Still to fix",
                    unknown: vi ? "Có thể có dùng · chưa xác nhận" : "Possible use · not confirmed",
                  }[place.state];
      return (
        <li key={offset + i} className="space-y-1 border-b border-border py-2">
          <p>
            <code className="break-all">
              {place.path}:{place.line}
            </code>
          </p>
          <p>
            <strong>{state}</strong> · {impactReason(place.reason, locale)}
          </p>
        </li>
      );
    });
  }
  return (
    <>
      <ul>{rows(first, 0)}</ul>
      {rest.length > 0 && (
        <details>
          <summary className="cursor-pointer py-2">
            {vi ? "Xem thêm" : "Show more"} ({rest.length})
          </summary>
          <ul>{rows(rest, 10)}</ul>
        </details>
      )}
    </>
  );
}

export function ImpactReport({
  impacts,
  truncated,
  locale,
  question,
  questionTaskKey,
  questionAnswered,
}: {
  impacts: Impact[];
  truncated: boolean;
  locale: "en" | "vi";
  question?: ReactNode;
  questionTaskKey?: string | null;
  questionAnswered?: boolean;
}) {
  const vi = locale === "vi";
  if (!impacts.length && !truncated) return null;
  return (
    <section
      className="min-w-0 space-y-5 rounded-xl border border-border bg-card p-5 wrap-anywhere"
      aria-labelledby="impact-title"
    >
      <div>
        <h2 id="impact-title" className="text-xl font-semibold">
          {vi ? "Ảnh hưởng" : "Impact"}
        </h2>
        <p className="text-muted-foreground">
          {vi ? "Thay đổi và những nơi sử dụng" : "Changes and the places that use them"}
        </p>
      </div>
      {[...impacts]
        .sort((a, b) => a.taskKey.localeCompare(b.taskKey, "en", { numeric: true }))
        .map(({ current, previous, relatedTests, currentReturned, previousReturned, taskKey }) => {
          const confirmed = current.places.filter((p) => p.state !== "unknown");
          const possible = current.places.filter((p) => p.state === "unknown");
          const names = [...new Set(current.places.map((p) => p.name))];
          const fixedAfterReturn =
            previousReturned &&
            previous?.places.some(
              (old) =>
                old.state === "broken" &&
                current.places.some(
                  (place) =>
                    place.state === "fixed" &&
                    place.path === old.path &&
                    place.line === old.line &&
                    place.name === old.name,
                ),
            );
          const hasQuestion =
            question &&
            questionTaskKey === taskKey &&
            current.places.some((p) => p.action === "ask_owner" && p.state === "broken");
          return (
            <div key={taskKey} className="min-w-0 space-y-4 border-t border-border pt-4">
              <div className="flex flex-wrap justify-between gap-2">
                <h3 className="font-semibold">{taskKey}</h3>
                <strong>
                  {hasQuestion
                    ? questionAnswered
                      ? vi
                        ? "Đã ghi nhận câu trả lời"
                        : "Answer recorded"
                      : vi
                        ? "Chờ bạn trả lời"
                        : "Waiting for your answer"
                    : previous?.state === "broken" && current.state === "ok" && fixedAfterReturn
                      ? vi
                        ? "Đã trả lại, sau đó đã sửa"
                        : "Sent back, then fixed"
                      : previous?.state === "broken" && current.state === "ok"
                        ? vi
                          ? "Lần trước còn lỗi, lần này đã kiểm"
                          : "Previously broken, now checked"
                        : current.state === "broken"
                          ? currentReturned
                            ? vi
                              ? "Đã trả lại cho agent"
                              : "Sent back to the agent"
                            : vi
                              ? "Còn nơi cần sửa"
                              : "Places still need fixing"
                          : current.state === "not_checked"
                            ? vi
                              ? "Chưa kiểm đầy đủ"
                              : "Not fully checked"
                            : vi
                              ? "Đã kiểm các nơi xác nhận"
                              : "Confirmed places checked"}
                </strong>
              </div>
              {current.mode === "without_map" && (
                <p>
                  {impactReason("without_map", locale)}{" "}
                  {vi
                    ? "Các bước test và review thông thường vẫn được thực hiện."
                    : "The usual tests and review still apply."}
                </p>
              )}
              <div>
                <h4 className="font-semibold">{vi ? "Đã thay đổi" : "Changed"}</h4>
                <p>
                  {names.length
                    ? names.map((name, i) => (
                        <span key={name}>
                          {i > 0 && ", "}
                          <code>{name}</code>
                        </span>
                      ))
                    : vi
                      ? "Chưa có số liệu"
                      : "No data"}
                </p>
              </div>
              {confirmed.length > 0 && (
                <div>
                  <h4 className="font-semibold">{vi ? "Những nơi sử dụng" : "Places that use it"}</h4>
                  <PlaceList
                    places={confirmed}
                    previous={previous}
                    currentReturned={currentReturned}
                    previousReturned={previousReturned}
                    locale={locale}
                  />
                </div>
              )}
              {possible.length > 0 && (
                <div>
                  <h4 className="font-semibold">{vi ? "Nơi có thể sử dụng" : "Possible uses"}</h4>
                  <PlaceList
                    places={possible}
                    previous={previous}
                    currentReturned={currentReturned}
                    previousReturned={previousReturned}
                    locale={locale}
                  />
                </div>
              )}
              {!confirmed.length && (
                <p>
                  {impactReason("no_confirmed_uses", locale)}{" "}
                  {vi
                    ? "Có thể bỏ sót lời gọi động; vẫn cần test và review."
                    : "Dynamic calls may be missed; tests and review still matter."}
                </p>
              )}
              {current.counts.not_checked > 0 && (
                <p>
                  {vi
                    ? `Chưa kiểm ${current.counts.not_checked} mục.`
                    : `${current.counts.not_checked} items not checked.`}
                </p>
              )}
              {current.truncated && (
                <p>{vi ? "Danh sách nơi dùng đã bị cắt." : "The places list was cut short."}</p>
              )}
              {current.reasons
                .filter(
                  (r) =>
                    ![
                      "without_map",
                      "no_confirmed_uses",
                      "cycles_not_checked",
                      "front_end_not_checked",
                    ].includes(r),
                )
                .map((reason) => (
                  <p key={reason}>{impactReason(reason, locale)}</p>
                ))}
              {hasQuestion && question}
              <div className="space-y-2 border-t border-border pt-4">
                <h4 className="font-semibold">
                  {relatedTests
                    ? vi
                      ? "Test liên quan chạy trước"
                      : "Related tests run first"
                    : vi
                      ? "Test liên quan được tìm thấy"
                      : "Related tests identified"}
                </h4>
                {current.tests.length ? (
                  <ul className="space-y-1">
                    {current.tests.map((test) => (
                      <li key={test}>
                        <code className="break-all">{test}</code>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p>{vi ? "Chưa có số liệu" : "No data"}</p>
                )}
                {relatedTests ? (
                  <p>
                    {vi
                      ? `Kết quả nhóm: đã chạy ${relatedTests.executed}, đạt ${relatedTests.passed}, không đạt ${relatedTests.failed}, bỏ qua ${relatedTests.skipped}.`
                      : `Group result: ${relatedTests.executed} run, ${relatedTests.passed} passed, ${relatedTests.failed} failed, ${relatedTests.skipped} skipped.`}{" "}
                    {vi ? "Không có kết quả riêng từng file." : "Individual file results are not available."}
                  </p>
                ) : (
                  <p>{vi ? "Chưa có số liệu về kết quả test liên quan." : "No related test result data."}</p>
                )}
                <p className="text-muted-foreground">
                  {vi ? "Bộ test đầy đủ vẫn cần được chạy." : "The full test suite is still required."}
                </p>
              </div>
              <div className="space-y-2 border-t border-border pt-4">
                <h4 className="font-semibold">{vi ? "Vòng import mới" : "New import cycles"}</h4>
                {current.new_cycles.length ? (
                  current.new_cycles.map((cycle, i) => (
                    <p key={i} className="break-all">
                      {cycle.join(" → ")}
                    </p>
                  ))
                ) : (
                  <p>
                    {current.reasons.some((r) =>
                      ["cycles_not_checked", "deadline", "internal_error"].includes(r),
                    )
                      ? impactReason("cycles_not_checked", locale)
                      : vi
                        ? "Không phát hiện."
                        : "None found."}
                  </p>
                )}
              </div>
              {current.reasons.includes("front_end_not_checked") && (
                <div className="space-y-1 rounded-md border border-border bg-muted p-3">
                  <h4 className="font-semibold">{impactReason("front_end_not_checked", locale)}</h4>
                  <p>
                    {vi
                      ? "Chưa thể kiểm đầy đủ liên hệ từ API tới các trang giao diện."
                      : "The links from the API to the pages could not be fully checked."}
                  </p>
                </div>
              )}
            </div>
          );
        })}
      {truncated && <p>{vi ? "Danh sách task đã bị cắt." : "The task list was cut short."}</p>}
    </section>
  );
}
