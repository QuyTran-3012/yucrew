import { expect, test } from "./support";

test("manages dependencies and pausing across two projects", async ({ page, password }) => {
  test.setTimeout(60000);
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);
  await page.getByRole("combobox", { name: "Project" }).selectOption({ label: "Notes" });

  await page.goto("/manager");
  const waiting = page.getByRole("table", { name: "Waiting for you" });
  await expect(waiting.getByRole("row").filter({ hasText: "Notes" }).first()).toBeVisible();
  const other = waiting.getByRole("row").filter({ hasText: "Reading List" });
  await expect(other).toContainText("Document and validate the agent configuration format");
  await other.getByRole("link").click();
  await expect(page.getByRole("heading", { name: /REQ-001.*Plan/ })).toBeVisible();
  await expect(page.getByRole("combobox", { name: "Project" })).toHaveValue("fixture-reading");

  await page.goto("/requests");
  await page.getByRole("combobox", { name: "Project" }).selectOption({ label: "Notes" });
  await page.getByRole("button", { name: "New request" }).click();
  const form = page.getByRole("dialog");
  await form.getByLabel("Title", { exact: true }).fill("Portfolio dependency draft");
  await form.getByRole("radio", { name: /Small change/ }).check();
  await form.getByRole("button", { name: "Save draft" }).click();
  await expect(page.getByRole("heading", { name: /Portfolio dependency draft/, level: 1 })).toBeVisible();
  const draftUrl = page.url();
  const dependencies = page
    .locator("section")
    .filter({ has: page.getByRole("heading", { name: "Dependencies", exact: true }) });
  await dependencies.getByRole("button", { name: "Edit", exact: true }).click();
  const choose = page.getByRole("dialog", { name: "Choose required requests" });
  await choose.getByRole("checkbox", { name: /REQ-071/ }).check();
  await choose.getByRole("button", { name: "Save", exact: true }).click();
  await expect(choose).toBeHidden();
  await page.reload();
  await expect(dependencies.getByRole("link", { name: /REQ-071/ })).toBeVisible();
  await dependencies.getByRole("link", { name: /REQ-071/ }).click();
  const neededBy = page.locator("section").filter({ has: page.getByRole("heading", { name: "Needed by" }) });
  await expect(neededBy.getByRole("link", { name: /Portfolio dependency draft/ })).toHaveAttribute(
    "href",
    new URL(draftUrl).pathname,
  );

  const otherSnapshot = "/api/v1/projects/fixture-reading/snapshot";
  const beforeResponse = await page.request.get(otherSnapshot);
  expect(beforeResponse.ok()).toBeTruthy();
  const before = (await beforeResponse.json()) as { requests: { data: { key: string; status: string } }[] };
  const status = before.requests.find((r) => r.data.key === "REQ-001")?.data.status;
  expect(status).toBe("waiting_approval");
  await page.goto("/requests");
  await page.getByRole("button", { name: "Pause all", exact: true }).click();
  const pause = page.getByRole("dialog");
  await expect(
    pause.getByRole("list", { name: "Requests affected by pause all" }).getByText(/REQ-071/),
  ).toBeVisible();
  await expect(pause.getByText("Document and validate the agent configuration format")).toHaveCount(0);
  await pause.getByRole("button", { name: "Confirm pause" }).click();
  await expect(pause.getByRole("status").filter({ hasText: "Pause results received" })).toBeVisible();
  const afterResponse = await page.request.get(otherSnapshot);
  expect(afterResponse.ok()).toBeTruthy();
  const after = (await afterResponse.json()) as typeof before;
  expect(after.requests.find((r) => r.data.key === "REQ-001")?.data.status).toBe(status);

  await page.goto("/admin/audit");
  const audit = page.getByRole("table", { name: "Audit" });
  await expect(audit.getByRole("row").filter({ hasText: "request.dependencies_changed" })).toBeVisible();
  await expect(audit.getByRole("row").filter({ hasText: "request.paused" }).first()).toBeVisible();
});
