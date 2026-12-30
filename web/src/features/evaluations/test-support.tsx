import { render } from "@testing-library/react";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import type { StudioClient } from "@/lib/studio-client";
import { StudioProvider } from "@/lib/studio-provider";
import { Evaluations } from "./evaluations";

export function open(
  search = "",
  override: (client: StudioClient) => Partial<StudioClient> = () => ({}),
  locale: "en" | "vi" = "en",
) {
  localStorage.setItem("aegisflow.locale", locale);
  window.history.replaceState(null, "", `/evaluations${search}`);
  const harness = createHarness();
  const client = { ...harness.client, ...override(harness.client) };
  const view = render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Evaluations />
      </StudioProvider>
    </LocaleProvider>,
  );
  return { ...view, harness, client };
}
