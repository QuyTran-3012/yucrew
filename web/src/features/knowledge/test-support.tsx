import { fireEvent, render, screen, within } from "@testing-library/react";
import { createHarness } from "@/lib/fixture/test-harness";
import { LocaleProvider } from "@/lib/i18n/provider";
import type { StudioClient } from "@/lib/studio-client";
import { StudioProvider } from "@/lib/studio-provider";
import { Knowledge } from "./knowledge";

export function open(
  search = "",
  override: (client: StudioClient) => Partial<StudioClient> = () => ({}),
  locale: "en" | "vi" = "en",
) {
  localStorage.setItem("aegisflow.locale", locale);
  window.history.replaceState(null, "", `/knowledge${search}`);
  const harness = createHarness();
  const client = { ...harness.client, ...override(harness.client) };
  const view = render(
    <LocaleProvider>
      <StudioProvider client={client}>
        <Knowledge />
      </StudioProvider>
    </LocaleProvider>,
  );
  return { ...view, harness, client };
}

export const at = (source: string, version: string, scope = "project") =>
  `?source=${source}&version=${version}&scope=${scope}`;
export const press = async (name: string, inside?: HTMLElement) =>
  fireEvent.click(await (inside ? within(inside) : screen).findByRole("button", { name }));
export const dialog = () => screen.findByRole("dialog");
