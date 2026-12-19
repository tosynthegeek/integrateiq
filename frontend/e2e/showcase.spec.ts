import { expect, test } from "@playwright/test";

test("the demo link clears the footer on a small phone", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 568 });
  await page.goto("./");
  const demo = page.getByRole("link", { name: "Try the workflow demo" });
  await expect(demo).toBeInViewport();
  const bottom = await demo.evaluate((el) => el.getBoundingClientRect().bottom);
  const footer = await page.locator("footer").evaluate((el) => el.getBoundingClientRect().top);
  expect(bottom).toBeLessThan(footer);
});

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
    const link = (name: string) => page.getByRole("link", { name, exact: true });
    const navigate = async (name: string) => {
      const menu = button("Menu");
      const mobile = await menu.isVisible();
      if (mobile) await menu.click();
      const site = page.getByRole("navigation", { name: "Site" });
      await site.getByRole("link", { name, exact: true }).click();
      if (mobile) await expect(menu).toContainText(name);
      else await expect(page.locator("#pages [aria-current]")).toHaveAccessibleName(name);
      await fits();
    };
    const capture = async (name: string, fullPage = false) => {
      await page.evaluate(() => document.fonts.ready);
      await fits();
      await page.screenshot({ path: `test-results/${name}-${width}.png`, fullPage });
    };
    await expect(page.locator("h1")).toHaveAccessibleName("IntegrateIQ");
    await capture("home", true);
    expect(await page.evaluate(() => document.documentElement.scrollHeight)).toBeLessThanOrEqual(
      900,
    );
    await expect(page.getByText(/diagnose failures with AI/i)).toBeVisible();
    if (width > 1100) {
      const bounds = await page.locator("#pages").boundingBox();
      if (!bounds) throw new Error("Missing navigation");
      expect(bounds.x + bounds.width / 2).toBeCloseTo(width / 2, 0);
    } else {
      await button("Menu").click();
      await expect(page.locator("#pages a")).toHaveCount(7);
      await page.keyboard.press("Escape");
      await expect(page.locator("#pages")).toBeHidden();
    }
    await page.keyboard.press("0");
    await expect(page.locator(".site")).toHaveAttribute("data-theme", "light");
    await capture("light");
    await page.keyboard.press("2");
    await expect(page).toHaveURL(/platform\.html$/);
    await expect(page.locator(".site")).toHaveAttribute("data-theme", "light");
    await button("Dark mode").click();
    await capture("platform");
    await expect(page.locator(".capabilities a")).toHaveCount(6);
    await expect(page.locator(".instructions li")).toHaveCount(3);
    await link("See how to retry only the shipment").click();
    await expect(button("Send shipment")).toContainText("Failed");
    await navigate("Home");
    await link("Try the workflow demo").click();
    await expect(page).toHaveURL(/demo\.html$/);
    await expect(page.getByText(/Read-only recording/)).toBeVisible();
    const step = page.getByRole("region", { name: "Step details" });
    await expect(step).toContainText("HTTP 500");
    await capture("showcase");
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
    await navigate("Dashboard");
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
    await capture("gallery");
    await button("Enlarge").click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "Zoom in" }).click();
    await expect(dialog.getByRole("button", { name: "Fit width" })).toBeVisible();
    await page.keyboard.press("ArrowRight");
    await expect(dialog.getByText("Overview")).toBeVisible();
    await page.keyboard.press("ArrowLeft");
    await expect(dialog.getByText("Approved recovery")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(dialog).not.toBeVisible();
    await button("Next screenshot").click();
    await expect(page.locator("figcaption")).toContainText("Overview");
    await navigate("Architecture");
    await expect(page.locator(".route button")).toHaveCount(6);
    await expect(button("Queue")).toContainText("PostgreSQL");
    await button("Azure").click();
    await expect(button("Queue")).toContainText("Azure Service Bus");
    await button("Worker").click();
    await expect(page.locator("figcaption")).toContainText("destination");
    await capture("architecture", true);
    await button("Local").click();
    await expect(button("Worker")).toContainText("Local process");
    await navigate("Benchmarks");
    await expect(page.getByText(/One run per configuration/)).toBeVisible();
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
    await capture("results");
    await navigate("Docs");
    await expect(page.locator(".guides a")).toHaveCount(10);
    await expect(page.locator(".guides").getByText("Architecture")).toHaveAttribute(
      "href",
      /blob\/main\/docs\/architecture.md$/,
    );
    await expect(link("GitHub")).toHaveAttribute(
      "href",
      "https://github.com/tosynthegeek/integrateiq",
    );
    await link("IntegrateIQ home").click();
    await expect(page.locator("h1")).toHaveAccessibleName("IntegrateIQ");
    for (const legacy of ["benchmarks", "dashboard", "demo", "docs"]) {
      await page.goto(`./#${legacy}`);
      await expect(page).toHaveURL(new RegExp(`${legacy}\\.html$`));
      await page.reload();
      await expect(page.locator("h1")).toBeVisible();
    }
    expect(issues).toEqual([]);
  });
}
