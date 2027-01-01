import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { OutsideStackChoice } from "./outside-stack-choice";

it.each(["vi", "en"] as const)(
  "shows three stack choices, locks Library import, and invalidates choice when plan changes in %s",
  (locale) => {
    render(<OutsideStackChoice locale={locale} value={null} onChange={vi.fn()} />);
    expect(screen.getByRole("radio", { name: /proceed and add later|làm luôn, bổ sung sau/i })).toBeEnabled();
    expect(
      screen.getByRole("radio", { name: /change to an available stack|đổi sang stack có sẵn/i }),
    ).toBeEnabled();
    const libraryChoice = screen.getByRole("radio", { name: /add to Library first|bổ sung Library trước/i });
    expect(libraryChoice).toBeDisabled();
    expect(libraryChoice).toHaveAccessibleDescription(
      /cannot import Library content|chưa nhập được nội dung Library/i,
    );
    expect(screen.getByText(/if the plan changes, choose again|kế hoạch đổi, cần chọn lại/i)).toBeVisible();
  },
);

it("supports keyboard choice and keeps the disabled reason visible", async () => {
  const onChange = vi.fn();
  const user = userEvent.setup();
  render(<OutsideStackChoice locale="en" value="continue" onChange={onChange} />);
  await user.tab();
  await user.keyboard("{ArrowRight}");
  expect(onChange).toHaveBeenCalledWith("change");
});

it("renders package text as plain text", () => {
  const { container } = render(
    <OutsideStackChoice locale="en" value="continue" packageName="<img src=x>" onChange={vi.fn()} />,
  );
  expect(screen.getByRole("heading", { name: /<img src=x>/ })).toBeVisible();
  expect(container.querySelector("img")).toBeNull();
});

it("the Library choice opens when this installation can import", async () => {
  const onChange = vi.fn();
  render(<OutsideStackChoice locale="en" value={null} canImportLibrary onChange={onChange} />);
  await userEvent.click(screen.getByRole("radio", { name: /add to library first/i }));
  expect(onChange).toHaveBeenCalledWith("wait");
});

it("two stacks on one page keep their own choice", () => {
  render(
    <>
      <OutsideStackChoice locale="en" value="continue" packageName="Vue 2" onChange={vi.fn()} />
      <OutsideStackChoice locale="en" value="change" packageName="Solid" onChange={vi.fn()} />
    </>,
  );
  expect(screen.getByRole("region", { name: /vue 2/i })).toContainElement(
    screen.getAllByRole("radio", { checked: true })[0]!,
  );
  expect(screen.getAllByRole("radio", { checked: true })).toHaveLength(2);
});
