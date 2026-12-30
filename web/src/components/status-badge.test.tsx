import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { LocaleProvider, useLocale } from "@/lib/i18n/provider";
import { en } from "@/lib/i18n/en";
import { vi } from "@/lib/i18n/vi";
import { StatusBadge } from "./status-badge";

it.each([
  ["en", "Waiting for your answer"],
  ["vi", "Chờ bạn trả lời"],
])("translates the answer status in %s", (locale, label) => {
  localStorage.setItem("aegisflow.locale", locale);
  render(
    <LocaleProvider>
      <StatusBadge code="waiting_answer" />
    </LocaleProvider>,
  );
  expect(screen.getByText(label)).toBeVisible();
});
import { fireEvent } from "@testing-library/react";
const codes = [
  "planning",
  "planned",
  "queued",
  "running",
  "waiting_approval",
  "succeeded",
  "completed",
  "failed",
  "blocked",
  "paused",
  "skipped",
  "cancelled",
  "pr_open",
  "merged",
  "approved_waiting_github",
  "reconciliation_required",
  "merged_unverified",
  "outdated",
  "simulated",
  "registered",
  "checking",
  "permission_denied",
  "cloning",
  "clone_failed",
  "ready",
  "syncing",
  "sync_failed",
  "disabled",
  "archived",
  "unknown",
] as const;
function Switch() {
  const { setLocale } = useLocale();
  return <button onClick={() => setLocale("vi")}>switch</button>;
}
it("renders every known status in both languages and preserves unknown codes", () => {
  localStorage.clear();
  render(
    <LocaleProvider>
      <Switch />
      {codes.map((code) => (
        <StatusBadge key={code} code={code} />
      ))}
      <StatusBadge code="other-code" />
    </LocaleProvider>,
  );
  for (const code of codes) expect(screen.getAllByText(en[code]).length).toBeGreaterThan(0);
  fireEvent.click(screen.getByText("switch"));
  for (const code of codes) expect(screen.getAllByText(vi[code]).length).toBeGreaterThan(0);
  expect(screen.getByText("other-code")).toBeInTheDocument();
});
it.each(["running", "checking", "cloning", "syncing"])("%s spins only when live", (code) => {
  const { container, rerender } = render(<StatusBadge code={code} />);
  expect(container.querySelector(".animate-spin")).toBeNull();
  rerender(<StatusBadge code={code} live />);
  expect(container.querySelector(".animate-spin")).not.toBeNull();
});

it("keeps the badge on one line and prevents flex shrinking", () => {
  const { container } = render(<StatusBadge code="waiting_approval" />);
  const badge = container.firstElementChild;
  expect(badge).toHaveClass("whitespace-nowrap", "shrink-0");
});
