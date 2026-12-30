import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { LocaleProvider } from "@/lib/i18n/provider";
import { Screenshot } from "./screenshot";

it("includes visible loading text in the image button name", () => {
  render(
    <LocaleProvider>
      <Screenshot src="/image.png" sha256="abc" comparisonKey="sample" />
    </LocaleProvider>,
  );
  const button = screen.getByRole("button", { name: /Enlarge:.*Loading image…/ });
  fireEvent.load(screen.getByRole("img"));
  expect(button).not.toHaveAccessibleName(/Loading image/);
});
