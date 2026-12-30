import { fireEvent, render, screen } from "@testing-library/react";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it, vi } from "vitest";
import { Select, SelectField } from "./select";

describe("Select", () => {
  it("supports sizes, labels, disabled and invalid states and change events", () => {
    const change = vi.fn();
    render(
      <>
        <SelectField label="Filter" layout="inline">
          <Select size="sm" onChange={change}>
            <option>A</option>
            <option>B</option>
          </Select>
        </SelectField>
        <SelectField label="Form" layout="stacked">
          <Select disabled aria-invalid="true">
            <option>A</option>
          </Select>
        </SelectField>
      </>,
    );
    const filter = screen.getByLabelText("Filter");
    expect(filter).toHaveClass("h-(--control-height-sm)");
    expect(screen.getByLabelText("Form")).toHaveClass("h-(--control-height)");
    expect(screen.getByLabelText("Form")).toBeDisabled();
    expect(screen.getByLabelText("Form")).toHaveAttribute("aria-invalid", "true");
    expect(document.querySelectorAll('svg[aria-hidden="true"]')).toHaveLength(2);
    fireEvent.change(filter, { target: { value: "B" } });
    expect(change).toHaveBeenCalledOnce();
  });
  it("keeps the label apart from the options when it names the control by id", () => {
    render(
      <SelectField htmlFor="pick" label="Project" layout="stacked">
        <Select id="pick">
          <option>Notes</option>
        </Select>
      </SelectField>,
    );
    expect(screen.getByLabelText("Project")).toHaveAttribute("id", "pick");
    expect(document.querySelector("label")).toHaveTextContent(/^Project$/);
  });
  it("keeps native selects in the shared component only", () => {
    function files(dir: string): string[] {
      return readdirSync(dir, { withFileTypes: true }).flatMap((entry) =>
        entry.isDirectory() ? files(join(dir, entry.name)) : [join(dir, entry.name)],
      );
    }
    const offenders = files(join(process.cwd(), "src")).filter(
      (file) =>
        /\.tsx$/.test(file) &&
        !file.endsWith("/components/ui/select.tsx") &&
        new RegExp("<" + "select\\b").test(readFileSync(file, "utf8")),
    );
    expect(offenders).toEqual([]);
  });
});
