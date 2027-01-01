import { expect, test } from "@playwright/test";

for (const width of [360, 1440]) {
  for (const locale of ["en", "vi"] as const) {
    test(`new app design at ${width}px in ${locale}`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.emulateMedia({ colorScheme: "dark" });
      await page.addInitScript((locale) => {
        localStorage.setItem("aegisflow.locale", locale);
        localStorage.setItem(
          "aegisflow-fixture-first-run",
          JSON.stringify({
            mode: "trial",
            recoveryConfirmed: true,
            skippedSteps: [],
            closed: true,
            revision: 1,
          }),
        );
        localStorage.setItem(
          "aegisflow-bootstrap-intents",
          JSON.stringify({
            intents: {
              "design-demo": {
                id: "design-demo",
                status: "done",
                target: { owner: "example", name: "demo", branch: "main", visibility: "private" },
                operations: [
                  { code: "create_repository", status: "confirmed" },
                  { code: "create_seed", status: "confirmed" },
                ],
                stopCode: null,
                repositoryUrl: "https://github.com/example/demo",
                seedCommit: "a".repeat(40),
                repository: "none",
              },
            },
            keys: {},
          }),
        );
        localStorage.setItem(
          "aegisflow-bootstrap-links",
          JSON.stringify({
            links: {
              "design-project": {
                intentId: "design-demo",
                name: "Demo",
                status: "ready",
                requestId: null,
                baseMoved: false,
              },
            },
            keys: {},
          }),
        );
      }, locale);
      const externalRequests: string[] = [];
      await page.route("**/*", (route) => {
        const host = new URL(route.request().url()).hostname;
        if (host !== "127.0.0.1" && host !== "localhost") {
          externalRequests.push(host);
          return route.abort();
        }
        return route.continue();
      });
      await page.goto("/projects/new?intent=design-demo");
      const choices = page.getByRole("radio");
      await expect(choices).toHaveCount(2, { timeout: 15000 });
      await expect(choices.nth(0)).toBeChecked();
      await expect(
        page.getByText(
          locale === "vi" ? /AI thiết kế và rà app trước/ : /AI designs and reviews the app first/,
        ),
      ).toBeVisible();
      await choices.nth(0).focus();
      await page.keyboard.press("ArrowDown");
      await expect(choices.nth(1)).toBeChecked();
      await expect(choices.nth(1)).toBeFocused();
      await expect(
        page.getByText(
          locale === "vi" ? /Kế hoạch được dựng từ mẫu/ : /A plan is prepared from the template/,
        ),
      ).toBeVisible();
      await page.keyboard.press("ArrowUp");
      await expect(choices.nth(0)).toBeChecked();
      await expect(choices.nth(0)).toBeFocused();
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      const color = await page.locator("body").evaluate((body) => getComputedStyle(body).backgroundColor);
      expect(color).not.toBe("rgb(255, 255, 255)");
      await page.screenshot({ path: `/tmp/k32-create-app-${width}-${locale}.png`, fullPage: true });
      await expect(choices.nth(0)).toBeFocused();
      await page.keyboard.press("Tab");
      const open = page.getByRole("button", {
        name: locale === "vi" ? "Mở request đầu tiên" : "Open the first request",
      });
      await expect(open).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(page.getByRole("link", { name: /REQ-001/ })).toBeVisible();
      await expect(page.getByRole("radio")).toHaveCount(0);
      expect(externalRequests).toEqual([]);
    });
  }
}
