import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import type { DesignReview } from "@/generated/contracts";
import { DesignReviewView } from "./design-review";
import { designSample } from "./sample";

const review: DesignReview = {
  design_digest: "a".repeat(64),
  same_cli: false,
  findings: [
    {
      id: "consider-1",
      level: "consider",
      section: "endpoint-create-order",
      reason: "Consider paging the order list.",
      suggestion: "Use a cursor.",
    },
    {
      id: "must-1",
      level: "must_fix",
      section: "table-orders",
      reason: "Keep the price at purchase time.",
      suggestion: "Store unit_price.",
    },
  ],
};

it.each(["vi", "en"] as const)("orders review points and names design parts in %s", (locale) => {
  render(<DesignReviewView locale={locale} design={designSample} review={review} />);
  const list = screen.getByRole("list");
  const points = within(list).getAllByRole("listitem");
  expect(points[0]).toHaveTextContent(/must_fix/);
  expect(points[0]).toHaveTextContent("orders");
  expect(points[1]).toHaveTextContent(/consider/);
  expect(points[1]).toHaveTextContent("POST /api/orders");
});

it.each(["vi", "en"] as const)("shows an unreviewed reason without implying approval in %s", (locale) => {
  render(
    <DesignReviewView
      locale={locale}
      design={designSample}
      review={null}
      notReviewedReason="Both review attempts timed out."
    />,
  );
  expect(screen.getByText(/not reviewed|chưa được rà/i)).toBeVisible();
  expect(screen.getByText("Both review attempts timed out.")).toBeVisible();
  expect(screen.queryByText(/passed|approved|đạt|thông qua/i)).toBeNull();
});

it.each(["vi", "en"] as const)("marks same AI type and findings left after repair in %s", (locale) => {
  render(
    <DesignReviewView
      locale={locale}
      design={designSample}
      review={{ ...review, same_cli: true }}
      repairRoundExhausted
    />,
  );
  expect(screen.getByText(/same AI type as designer|cùng loại AI đã thiết kế/i)).toBeVisible();
  expect(screen.getByText(/still open after the repair round|vẫn còn mở sau lượt sửa/i)).toBeVisible();
});

it.each(["vi", "en"] as const)("states when the review has no findings in %s", (locale) => {
  render(<DesignReviewView locale={locale} design={designSample} review={{ ...review, findings: [] }} />);
  expect(screen.getByText(/no review points|không có điểm rà/i)).toBeVisible();
});

it("renders all finding fields as text", () => {
  const { container } = render(
    <DesignReviewView
      locale="en"
      design={{
        ...designSample,
        data: [{ ...designSample.data[0]!, name: "<img src=x>" }, ...designSample.data.slice(1)],
      }}
      review={{
        ...review,
        findings: [
          {
            ...review.findings[0]!,
            section: "table-orders",
            reason: "<script>alert(1)</script>",
            suggestion: "<a href='/'>open</a>",
          },
        ],
      }}
    />,
  );
  expect(screen.getByText(/<img src=x>/)).toBeVisible();
  expect(screen.getByText(/<script>alert\(1\)<\/script>/)).toBeVisible();
  expect(screen.getByText(/<a href=/)).toBeVisible();
  expect(container.querySelector("img,script,a")).toBeNull();
});
