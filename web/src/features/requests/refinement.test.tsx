import { fireEvent, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { RequestTasks } from "./request-tasks";
import { RequestPlan } from "./request-plan";
import { renderRequest, requestHarness } from "./test-support";

describe.each(["en", "vi"] as const)("refined plan in %s", (locale) => {
  it("labels pieces and hides retired work", async () => {
    const harness = requestHarness();
    const snapshot = await harness.client.snapshot(harness.projectId);
    const request = snapshot.requests.find(
      (item) =>
        item.plans.length && snapshot.tasks.some((task) => task.data.request_id === item.data.request_id),
    )!;
    const plan = request.plans.at(-1)!;
    const task = snapshot.tasks.find((item) => item.data.request_id === request.data.request_id)!;
    const source = structuredClone(task);
    source.data.key = "TASK-OLD";
    snapshot.tasks.push(source);
    plan.refinement = {
      approvedVersion: 2,
      approvedDigest: plan.data.digest,
      approvedPlan: plan.data,
      pieces: [{ taskKey: task.data.key, splitFrom: source.data.key }],
    };
    renderRequest(<RequestTasks request={request} snapshot={snapshot} />, harness, locale);
    expect(
      screen.getByText(locale === "vi" ? "Tách từ TASK-OLD" : "Split from TASK-OLD"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/TASK-OLD ·/)).not.toBeInTheDocument();
  });
  it("shows the approved plan on demand", async () => {
    const harness = requestHarness();
    const snapshot = await harness.client.snapshot(harness.projectId);
    const request = snapshot.requests.find((item) => item.plans.length)!;
    const plan = request.plans.at(-1)!;
    const approved = structuredClone(plan.data);
    Object.assign(plan, {
      refinement: {
        approvedVersion: 2,
        approvedDigest: approved.digest,
        approvedPlan: approved,
        pieces: [
          { taskKey: "TASK-6", splitFrom: "TASK-3" },
          { taskKey: "TASK-7", splitFrom: "TASK-3" },
        ],
      },
    });
    renderRequest(<RequestPlan request={request} snapshot={snapshot} />, harness, locale);
    expect(screen.getByText(/TASK-3.*TASK-6.*TASK-7/)).toBeInTheDocument();
    fireEvent.click(screen.getByText(locale === "vi" ? "Xem bản đã duyệt" : "View approved plan"));
    expect(screen.getAllByText(new RegExp(approved.tasks[0].title)).length).toBeGreaterThan(1);
  });
});
