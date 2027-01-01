import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { droppedSkillsSample } from "./sample";
import { SkillsDropped } from "./skills-dropped";

it.each(["vi", "en"] as const)("shows over-limit skills in their order in %s", (locale) => {
  render(<SkillsDropped locale={locale} skills={droppedSkillsSample} />);
  expect(screen.getByText("over_limit")).toBeVisible();
  const list = screen.getByRole("list");
  expect([...list.querySelectorAll("li")].map((item) => item.textContent)).toEqual([
    expect.stringMatching(/shop-extra/),
    expect.stringMatching(/shop-tax/),
  ]);
  expect(within(list).getByText(/11|11e/)).toBeVisible();
});

it("renders dropped skill text as plain text", () => {
  const { container } = render(
    <SkillsDropped locale="en" skills={[{ ...droppedSkillsSample[0], id: "<img src=x>" }]} />,
  );
  expect(screen.getByText("<img src=x>")).toBeVisible();
  expect(container.querySelector("img,a")).toBeNull();
});
