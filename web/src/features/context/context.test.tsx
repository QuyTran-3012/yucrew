import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { Agents } from "./agents";
import { reasonCodes, en, vi } from "./messages";

it("translates every blocking reason", () => {
  for (const code of reasonCodes) {
    expect(en[`context.reason.${code}`]).toBeTruthy();
    expect(vi[`context.reason.${code}`]).toBeTruthy();
  }
});
it.each(["en", "vi"] as const)("explains an unavailable registry in %s", async (locale) => {
  localStorage.setItem("aegisflow.locale", locale);
  const h = createHarness();
  h.client.agentRegistry = async () => {
    throw new Error("context_config_unavailable");
  };
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    locale === "vi" ? "Cấu hình agent và kỹ năng" : "Agent and skill configuration",
  );
  localStorage.clear();
});
it.each(["en", "vi"] as const)("explains source selection in %s", async (locale) => {
  const { selectionReason } = await import("./messages");
  expect(selectionReason("instruction", locale)).not.toBe("instruction");
  expect(selectionReason("deps_any", locale)).not.toBe("deps_any");
  expect(selectionReason("over_limit", locale)).toBe(
    locale === "vi"
      ? "Bị bỏ vì stage đã đạt giới hạn skill"
      : "Left out because the stage skill limit was reached",
  );
  expect(selectionReason("unknown", locale)).not.toBe("unknown");
});
it("describes the permission briefly", async () => {
  localStorage.setItem("aegisflow.locale", "en");
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <Agents />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(
    await screen.findAllByText(/Writes in a separate copy, only files the plan allows/),
  ).not.toHaveLength(0);
  localStorage.clear();
});
