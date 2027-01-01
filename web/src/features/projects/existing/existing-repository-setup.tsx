"use client";

import { PageHeader } from "@/components/page-header";
import { Card } from "@/components/ui/card";
import { useLocale } from "@/lib/i18n/provider";
import { ExistingRepositoryStepOne } from "./step-one";
import { ExistingRepositoryStepTwo } from "./step-two";
import { ExistingRepositoryStepThree } from "./step-three";
import { useExistingRepository } from "./use-existing-repository";

const text = {
  en: {
    title: "Create a project from an existing repository",
    description: "Bring an existing repository into YuCrew without opening a terminal.",
    steps: ["Project and repository", "Check GitHub access", "Choose branch and connect"],
    edit: "Edit",
  },
  vi: {
    title: "Tạo project từ repository có sẵn",
    description: "Đưa mã nguồn đã có vào YuCrew, không cần mở terminal.",
    steps: ["Project và repository", "Kiểm quyền GitHub", "Chọn nhánh và kết nối"],
    edit: "Sửa",
  },
} as const;

export function ExistingRepositorySetup() {
  const { locale } = useLocale();
  const t = text[locale];
  const state = useExistingRepository();

  return (
    <div className="mx-auto w-full max-w-3xl space-y-6 min-w-0">
      <PageHeader title={t.title} description={t.description} />
      <div className="space-y-3" aria-label={locale === "vi" ? "Các bước thiết lập" : "Setup steps"}>
        {t.steps.map((title, index) => {
          const number = index + 1;
          const complete = number < state.step;
          const active = number === state.step;
          return (
            <Card key={title} className="min-w-0 p-4 sm:p-6">
              <div className="flex min-w-0 items-start gap-3">
                <span
                  aria-hidden="true"
                  className="grid size-8 shrink-0 place-items-center rounded-full border border-border text-sm font-semibold"
                >
                  {complete ? "✓" : number}
                </span>
                <div className="min-w-0 flex-1 space-y-4">
                  <h2
                    id={active ? `existing-step-${number}-title` : undefined}
                    className="text-lg font-semibold"
                  >
                    {title}
                  </h2>
                  {active && number === 1 && <ExistingRepositoryStepOne state={state} locale={locale} />}
                  {active && number === 2 && <ExistingRepositoryStepTwo state={state} locale={locale} />}
                  {(active || (number === 3 && state.tokenStatus?.stored && state.tokenStatus.simulated)) &&
                    number === 3 && <ExistingRepositoryStepThree state={state} locale={locale} />}
                  {!active && state.step > 1 && number === 1 && (
                    <p className="break-words text-sm text-muted-foreground">
                      {state.name} · {state.address || (locale === "vi" ? "Chưa có số liệu" : "No data")}
                    </p>
                  )}
                  {complete && (
                    <button
                      type="button"
                      className="text-sm text-link underline-offset-4 hover:underline focus-visible:outline-3 focus-visible:outline-offset-3 focus-visible:outline-ring"
                      onClick={() => state.setStep(number === 1 ? 1 : 2)}
                    >
                      {t.edit}
                    </button>
                  )}
                  {state.connected && number === 1 && (
                    <p className="break-words text-sm text-muted-foreground">
                      {state.name} · {state.connected.url}
                    </p>
                  )}
                  {state.connected && number === 2 && (
                    <p className="text-sm text-muted-foreground">
                      {locale === "vi" ? "Quyền GitHub đã kiểm" : "GitHub permissions checked"}
                    </p>
                  )}
                </div>
              </div>
            </Card>
          );
        })}
      </div>
    </div>
  );
}
