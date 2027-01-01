import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { DesignChoice } from "./design-choice";

it.each(["vi", "en"] as const)("shows the three choices in %s", (locale) => {
  render(<DesignChoice locale={locale} value="auto" hasCode onChange={vi.fn()} />);
  expect(screen.getByRole("radio", { name: /automatic|tự động/i })).toBeInTheDocument();
  expect(screen.getByRole("radio", { name: /always|luôn thiết kế/i })).toBeInTheDocument();
  expect(screen.getByRole("radio", { name: /skip|bỏ qua/i })).toBeInTheDocument();
});

it.each(["vi", "en"] as const)("locks skip with a reason when the repository has no code in %s", (locale) => {
  render(<DesignChoice locale={locale} value="auto" hasCode={false} onChange={vi.fn()} />);
  const skip = screen.getByRole("radio", { name: /skip|bỏ qua/i });
  expect(skip).toBeDisabled();
  expect(skip).toHaveAccessibleDescription(/repo|repository|mã|code/i);
});

it.each(["bugfix", "small-change"] as const)("omits the choice for %s", (requestKind) => {
  const { container } = render(
    <DesignChoice locale="en" requestKind={requestKind} value="auto" hasCode onChange={vi.fn()} />,
  );
  expect(container).toBeEmptyDOMElement();
});

it("supports keyboard selection and reports the selected choice", async () => {
  const onChange = vi.fn();
  render(<DesignChoice locale="en" value="auto" hasCode onChange={onChange} />);
  const user = userEvent.setup();
  await user.tab();
  expect(screen.getByRole("radio", { name: /automatic/i })).toHaveFocus();
  await user.keyboard("{ArrowDown}");
  expect(onChange).toHaveBeenCalledWith("always");
  expect(screen.getByRole("radio", { name: /always/i })).toHaveFocus();
});
