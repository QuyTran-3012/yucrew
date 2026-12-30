import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Button } from "./button";

describe("Button", () => {
  it("supports variants and sizes", () => {
    render(
      <>
        <Button variant="outline" size="sm">
          Outline
        </Button>
        <Button variant="link">Link</Button>
        <Button>Default</Button>
        <Button size="icon" aria-label="Icon" />
      </>,
    );
    expect(screen.getByRole("button", { name: "Outline" })).toHaveClass(
      "border-input",
      "h-(--control-height-sm)",
    );
    expect(screen.getByRole("button", { name: "Default" })).toHaveClass("h-(--control-height)");
    expect(screen.getByRole("button", { name: "Icon" })).toHaveClass("size-(--control-height-sm)");
    expect(screen.getByRole("button", { name: "Link" })).toHaveClass(
      "text-link",
      "after:min-h-(--control-height-sm)",
    );
    expect(screen.getByRole("button", { name: "Link" })).not.toHaveClass("h-(--control-height)");
  });
  it("disables interaction", () => {
    render(<Button disabled>Disabled</Button>);
    expect(screen.getByRole("button")).toBeDisabled();
  });
});
