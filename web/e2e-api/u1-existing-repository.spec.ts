import { expect, test } from "./support";

test("creates an existing-repository project and resumes simulated GitHub after reload", async ({
  page,
  password,
}) => {
  test.setTimeout(90000);
  await page.setViewportSize({ width: 360, height: 800 });
  await page.goto("/login");
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/overview/);

  await page.goto("/projects/new");
  await page.getByRole("button", { name: /existing repository/i }).click();
  await page.getByLabel("Project name").fill("U1 Existing Repository");
  await page.getByLabel("Repository address").fill("https://github.com/example/u1-existing");
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Check GitHub access" })).toBeVisible();
  await expect(page).toHaveURL(/[?&]project=/);
  const projectId = new URL(page.url()).searchParams.get("project");
  expect(projectId).toBeTruthy();
  const port = process.env.E2E_API_PORT ?? "18100";
  const response = await page.request.post(`http://127.0.0.1:${port}/__test__/fault`, {
    data: { kind: "repository_connected", projectId, url: "https://github.com/example/u1-existing" },
  });
  expect(response.ok(), await response.text()).toBeTruthy();
  await page.reload();
  await expect(page.getByText("Repository connected")).toBeVisible();
  await expect(
    page
      .getByRole("status")
      .getByText("U1 Existing Repository · https://github.com/example/u1-existing · Default branch: main"),
  ).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);

  const bindings = await page.request.get(`/api/v1/projects/${projectId}/repositories`);
  expect(bindings.ok()).toBeTruthy();
  expect(await bindings.text()).toContain("u1-existing");
});
