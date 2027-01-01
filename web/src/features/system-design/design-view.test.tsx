import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { designSample, maximalDesignSample } from "./sample";
import { DesignView } from "./design-view";

it.each(["vi", "en"] as const)(
  "shows all design sections and resolves references by name in %s",
  (locale) => {
    render(<DesignView design={designSample} locale={locale} />);
    expect(screen.getByRole("heading", { name: /stack/i })).toBeVisible();
    expect(screen.getByText("Next.js", { exact: false })).toBeVisible();
    expect(screen.getByRole("heading", { name: "Order page" })).toBeVisible();
    expect(screen.getAllByRole("heading", { name: /^PostgreSQL/ })).toHaveLength(2);
    expect(screen.getByText("orders", { exact: true })).toBeVisible();
    expect(screen.getByText("POST /api/orders", { exact: true })).toBeVisible();
    expect(screen.getByText("Store price on the order line", { exact: true })).toBeVisible();
    expect(screen.getByText("Staff can access the shop.", { exact: true })).toBeVisible();
    expect(screen.queryByText("component-orders-page")).not.toBeInTheDocument();
    expect(screen.queryByText("table-orders")).not.toBeInTheDocument();
  },
);

it("renders AI supplied markup from every text field as characters", () => {
  const tag = (field: string) => `<b>${field}</b>`;
  const hostile = {
    ...designSample,
    stack: [
      {
        ...designSample.stack[0],
        name: tag("stack name"),
        version: tag("stack version"),
        reason: tag("stack reason"),
        change_reason: tag("stack change"),
      },
    ],
    components: [
      {
        ...designSample.components[0],
        name: tag("component name"),
        responsibility: tag("component responsibility"),
      },
    ],
    connections: [{ ...designSample.connections[0], description: tag("connection description") }],
    data: [
      {
        ...designSample.data[0],
        name: tag("table name"),
        fields: [{ ...designSample.data[0].fields[0], name: tag("field name"), type: tag("field type") }],
        relations: [{ ...designSample.data[1].relations[0], description: tag("relation description") }],
      },
    ],
    api: [
      {
        ...designSample.api[0],
        path: tag("API path"),
        input: tag("API input"),
        output: tag("API output"),
        permission: tag("API permission"),
      },
    ],
    layout: [
      {
        ...designSample.layout[0],
        path: tag("layout path"),
        responsibility: tag("layout responsibility"),
      },
    ],
    decisions: [
      {
        ...designSample.decisions[0],
        choice: tag("decision choice"),
        alternatives: tag("decision alternatives"),
        reason: tag("decision reason"),
      },
    ],
    assumptions: [{ ...designSample.assumptions[0], text: tag("assumption") }],
  } as typeof designSample;
  const { container } = render(<DesignView design={hostile} locale="en" />);
  for (const field of [
    "stack name",
    "stack version",
    "stack reason",
    "stack change",
    "component name",
    "component responsibility",
    "connection description",
    "table name",
    "field name",
    "field type",
    "relation description",
    "API path",
    "API input",
    "API output",
    "API permission",
    "layout path",
    "layout responsibility",
    "decision choice",
    "decision alternatives",
    "decision reason",
    "assumption",
  ]) {
    expect(container.textContent).toContain(tag(field));
  }
  expect(container.querySelector("img,script,a,b")).toBeNull();
});

it.each(["vi", "en"] as const)("explains each empty design section in one line in %s", (locale) => {
  const empty = {
    ...designSample,
    stack: [],
    components: [],
    connections: [],
    data: [],
    api: [],
    layout: [],
    decisions: [],
    assumptions: [],
  } as typeof designSample;
  render(<DesignView design={empty} locale={locale} />);
  expect(screen.getAllByText(locale === "vi" ? "Chưa có số liệu" : "No data")).toHaveLength(8);
});

it("keeps a design at contract limits readable and present", () => {
  render(<DesignView design={maximalDesignSample} locale="en" />);
  expect(screen.getAllByRole("article")).toHaveLength(12 + 20 + 40 + 30 + 60 + 30 + 20);
  expect(screen.getByText("Component 20", { exact: true })).toBeVisible();
  expect(screen.getByRole("heading", { name: "GET /api/shop-records/60" })).toBeVisible();
});
