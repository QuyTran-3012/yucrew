import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { DesignReturn } from "./design-return";

it.each(["vi", "en"] as const)("explains both return destinations and requires a reason in %s", (locale) => {
  render(
    <DesignReturn
      locale={locale}
      value="design"
      reason=""
      onChange={vi.fn()}
      onReasonChange={vi.fn()}
      onSubmit={vi.fn()}
    />,
  );
  expect(screen.getByRole("radio", { name: /revise design|sửa thiết kế/i })).toBeChecked();
  expect(screen.getByText(/rerun design, review and plan|chạy lại thiết kế, rà và kế hoạch/i)).toBeVisible();
  expect(screen.getByText(/revise plan only|chỉ sửa kế hoạch/i)).toBeVisible();
  expect(screen.getByRole("button", { name: /confirm return|xác nhận trả về/i })).toBeDisabled();
  expect(screen.getByRole("textbox", { name: /reason|lý do/i })).toBeRequired();
});

it("allows keyboard choice, requires text, and submits the selected destination", async () => {
  const onChange = vi.fn();
  const onReasonChange = vi.fn();
  const onSubmit = vi.fn();
  const user = userEvent.setup();
  const { rerender } = render(
    <DesignReturn
      locale="en"
      value="design"
      reason=""
      onChange={onChange}
      onReasonChange={onReasonChange}
      onSubmit={onSubmit}
    />,
  );
  await user.tab();
  await user.keyboard("{ArrowDown}");
  expect(onChange).toHaveBeenCalledWith("plan");
  await user.tab();
  await user.type(screen.getByRole("textbox", { name: /reason/i }), "Update the task breakdown.");
  expect(onReasonChange).toHaveBeenCalled();
  rerender(
    <DesignReturn
      locale="en"
      value="plan"
      reason="Update the task breakdown."
      onChange={onChange}
      onReasonChange={onReasonChange}
      onSubmit={onSubmit}
    />,
  );
  await user.click(screen.getByRole("button", { name: /confirm return/i }));
  expect(onSubmit).toHaveBeenCalledWith("plan", "Update the task breakdown.");
});

it("renders an injected reason as plain text", () => {
  const { container } = render(
    <DesignReturn
      locale="en"
      value="plan"
      reason="<img src=x>"
      onChange={vi.fn()}
      onReasonChange={vi.fn()}
      onSubmit={vi.fn()}
    />,
  );
  expect(screen.getByDisplayValue("<img src=x>")).toBeVisible();
  expect(container.querySelector("img")).toBeNull();
});
