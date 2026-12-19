import { expect, test } from "@playwright/test";

for (const width of [1360, 375]) {
  test(`public order walkthrough at ${width}px`, async ({ page, baseURL }) => {
    const issues: string[] = [];
    page.on("pageerror", (error) => issues.push(error.message));
    page.on("console", (message) => {
      if (message.type() === "error") issues.push(message.text());
    });
    page.on("request", (request) => {
      if (
        !baseURL ||
        !request.url().startsWith(baseURL) ||
        !["document", "script", "stylesheet", "font", "image"].includes(request.resourceType())
      ) {
        issues.push(request.url());
      }
    });
    await page.setViewportSize({ width, height: 900 });
    const fits = async () =>
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
        width,
      );
    await page.goto("./");
    const button = (name: string) => page.getByRole("button", { name });
    const step = page.getByRole("region", { name: "Step details" });
    await expect(step).toContainText("HTTP 500");
    await page.evaluate(() => document.fonts.ready);
    await fits();
    await page.screenshot({ path: `test-results/showcase-${width}.png` });
    await page.getByText("Inspect two sources").click();
    await expect(page.getByText(/ERP contract review/)).toBeVisible();
    await button("Record payment").click();
    await expect(step).toContainText("No request reached this step");
    await button("Successful order").click();
    await expect(button("Send shipment")).toContainText("Succeeded");
    await button("Shipment recovery").click();
    await expect(step).toContainText("Write access denied");
    await expect(step).not.toContainText("Attempt 2");
    await button("See approved recovery").click();
    await expect(step).toContainText("Attempt 2");
    await expect(button("Send shipment")).toContainText("Succeeded");
    await page.getByText("View full execution timeline").click();
    await expect(page.locator(".steps li")).toHaveCount(4);
    await expect(page.locator(".steps .attempt")).toHaveCount(5);
    await fits();
    await button("View original failure").click();
    await expect(button("Send shipment")).toContainText("Failed");
    const link = (name: string) => page.getByRole("link", { name, exact: true });
    await link("Dashboard").click();
    const gallery = page.getByRole("navigation", { name: "Dashboard screenshots" });
    await expect(gallery.getByRole("button")).toHaveCount(5);
    for (const view of await gallery.getByRole("button").all()) {
      await view.click();
      const image = page.getByRole("img", { name: /dashboard screenshot/ });
      await expect(image).toHaveAttribute("alt", new RegExp(await view.innerText()));
      await expect
        .poll(() => image.evaluate((img: HTMLImageElement) => img.naturalWidth))
        .toBeGreaterThan(1000);
      await expect(link("Full size")).toHaveAttribute(
        "href",
        (await image.getAttribute("src")) ?? "",
      );
      await fits();
    }
    await link("Benchmarks").first().click();
    for (const rate of await page.locator(".measurement strong span").all()) {
      await expect(rate).toHaveText(/^\d+\.\d{3}$/);
      expect(
        await rate.evaluate(
          (el) => el.clientHeight <= Number.parseFloat(getComputedStyle(el).lineHeight) + 1,
        ),
      ).toBe(true);
    }
    const details = page.locator("#benchmarks dl");
    await expect(details).toContainText("Verified writes300");
    await expect(details).toContainText("Extra writes0");
    await button("20 orders, 1 worker").click();
    await expect(details).toContainText("Verified writes60");
    await expect(details).toContainText("Queue wait p954.50 s");
    await button("20 orders, 4 workers").click();
    await expect(details).toContainText("Queue wait p952.00 s");
    await link("Docs").click();
    await expect(page.locator(".guides a")).toHaveCount(10);
    await expect(link("Architecture")).toHaveAttribute(
      "href",
      /blob\/main\/docs\/architecture.md$/,
    );
    await expect(link("View on GitHub")).toHaveAttribute(
      "href",
      "https://github.com/tosynthegeek/integrateiq",
    );
    await link("Back to the demo").click();
    await page.goto("./#benchmarks");
    await page.reload();
    await expect(page.getByRole("heading", { name: "Performance benchmarks" })).toBeInViewport();
    await page.screenshot({ path: `test-results/results-${width}.png` });
    await fits();
    expect(issues).toEqual([]);
  });
}
