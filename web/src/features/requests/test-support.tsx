import { render, type RenderResult } from "@testing-library/react";
import type { ReactElement } from "react";
import { LocaleProvider } from "@/lib/i18n/provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { StudioProvider } from "@/lib/studio-provider";

export function requestHarness() {
  return createHarness();
}

export function renderRequest(
  element: ReactElement,
  harness = requestHarness(),
  locale: "en" | "vi" = "en",
): RenderResult {
  localStorage.setItem("aegisflow.locale", locale);
  return render(
    <LocaleProvider>
      <StudioProvider client={harness.client}>{element}</StudioProvider>
    </LocaleProvider>,
  );
}
