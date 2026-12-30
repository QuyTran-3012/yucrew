import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { Table, TableCell, TableHead, TableRow } from "./table";

it("exposes stacked rows, labels and empty values", () => {
  render(
    <Table stacked>
      <thead role="rowgroup">
        <TableRow>
          <TableHead>Name</TableHead>
          <TableHead>Value</TableHead>
        </TableRow>
      </thead>
      <tbody role="rowgroup">
        <TableRow>
          <TableCell>Example</TableCell>
          <TableCell label="Value">No data</TableCell>
        </TableRow>
      </tbody>
    </Table>,
  );
  expect(screen.getByRole("table")).toHaveAttribute("data-stacked");
  expect(screen.getAllByRole("rowgroup")).toHaveLength(2);
  expect(screen.getAllByRole("row")).toHaveLength(2);
  expect(screen.getAllByRole("columnheader")).toHaveLength(2);
  expect(screen.getByRole("cell", { name: "No data" })).toHaveAttribute("data-label", "Value");
});
