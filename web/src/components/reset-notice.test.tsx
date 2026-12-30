import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { ResetNotice } from "./reset-notice";

it.each(["{broken", '{"version":-1}'])(
  "shows and dismisses a reset notice for invalid storage",
  async (raw) => {
    const h = createHarness();
    h.setRaw(raw);
    render(
      <LocaleProvider>
        <StudioProvider client={h.client}>
          <ResetNotice />
        </StudioProvider>
      </LocaleProvider>,
    );
    expect(await screen.findByRole("status")).toHaveTextContent(
      "The sample data was damaged and has been reset.",
    );
    await userEvent.setup().click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  },
);
it("does not show a notice on first visit", async () => {
  const h = createHarness();
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ResetNotice />
      </StudioProvider>
    </LocaleProvider>,
  );
  await waitFor(() => expect(screen.queryByRole("status")).not.toBeInTheDocument());
});
it("shows the notice in Vietnamese", async () => {
  localStorage.setItem("aegisflow.locale", "vi");
  const h = createHarness();
  h.setRaw("{broken");
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ResetNotice />
      </StudioProvider>
    </LocaleProvider>,
  );
  expect(await screen.findByRole("status")).toHaveTextContent("Dữ liệu mẫu bị hỏng và đã được đặt lại.");
  localStorage.removeItem("aegisflow.locale");
});

it("shows a reset only once across a new client after reload", async () => {
  const h = createHarness();
  h.setRaw("{broken");
  expect((await h.client.snapshot(h.projectId)).notice).toBe("reset");
  expect((await h.secondTab().snapshot(h.projectId)).notice).toBeUndefined();
});

it("acknowledges the reset notice after it is shown", async () => {
  const h = createHarness();
  h.setRaw("{broken");
  const acknowledge = vi.fn();
  h.client.acknowledgeNotice = acknowledge;
  render(
    <LocaleProvider>
      <StudioProvider client={h.client}>
        <ResetNotice />
      </StudioProvider>
    </LocaleProvider>,
  );
  await screen.findByRole("status");
  await waitFor(() => expect(acknowledge).toHaveBeenCalled());
});
