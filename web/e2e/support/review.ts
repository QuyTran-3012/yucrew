import { expect, test as base, type Page } from "@playwright/test";

export const test = base.extend<{ checkErrors: void }>({
  checkErrors: [
    async ({ context }, use) => {
      const errors: string[] = [];
      function watch(page: Page) {
        page.on("console", (message) => {
          if (message.type() === "error") errors.push(`console: ${message.text()}`);
        });
        page.on("pageerror", (error) => errors.push(`pageerror: ${error.message}`));
      }
      context.pages().forEach(watch);
      context.on("page", watch);
      await use();
      expect(errors).toEqual([]);
    },
    { auto: true },
  ],
});
export { expect };

export async function createRequest(page: Page, title: string, workflow: string, baseline = false) {
  await page.goto("/requests");
  await page.getByRole("combobox", { name: "Project" }).selectOption({ label: "Notes" });
  await page.getByRole("button", { name: "New request" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Title", { exact: true }).fill(title);
  await dialog.getByRole("radio", { name: new RegExp(workflow) }).check();
  if (baseline) await dialog.getByLabel("Approved design exists").check();
  await dialog.getByRole("button", { name: "Create request" }).click();
  await expect(page.getByRole("heading", { name: new RegExp(title), level: 1 })).toBeVisible();
}

export async function advanceToGate(page: Page) {
  const gate = page.getByRole("link", { name: "Waiting for approval · Review the waiting gate" });
  const advance = page.getByRole("button", { name: "Simulate next step" });
  for (let step = 0; step < 30; step++) {
    await expect.poll(async () => (await gate.isVisible()) || (await advance.isEnabled())).toBe(true);
    if (await gate.isVisible()) return;
    await advance.click();
    await expect
      .poll(async () => (await gate.isVisible()) || (await advance.getAttribute("aria-disabled")) !== "true")
      .toBe(true);
  }
  await expect(gate).toBeVisible();
}
