import { readFileSync } from "node:fs";
import { expect, type Page, test } from "@playwright/test";

async function signIn(page: Page, subject: string) {
  await page.goto("/");
  await page.getByLabel("Local access token").fill(`test-secret-${subject}`);
  await page.getByRole("button", { name: "Sign in" }).click();
}
async function review(page: Page, payment: string) {
  await page.getByRole("button", { name: "Run payment check" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("option")).toHaveCount(1);
  await expect(dialog.getByRole("option")).toContainText("Order check");
  await dialog.getByLabel("Payment ID").fill(payment);
  await dialog.getByLabel("Amount in minor units").fill("12500");
  await dialog.getByRole("button", { name: "Review check" }).click();
  await expect(dialog).toContainText(payment);
  await expect(dialog).toContainText("12500 USD");
}

test("operator confirms a check, safely retries a lost reply and inspects sanitized attempts", async ({
  page,
}) => {
  await signIn(page, "bad");
  await expect(page.getByRole("alert")).toContainText("token");
  await signIn(page, "sam");
  const history = page.getByRole("region", { name: "Execution history" });
  const detail = page.getByRole("region", { name: "Execution details" });
  await expect(history).toContainText("No executions yet");
  const keys: string[] = [];
  await page.route("**/workflows/*/executions", async (route) => {
    expect(route.request().headers()["expected-version"]).toBe("1");
    keys.push(route.request().headers()["idempotency-key"]);
    if (keys.length === 1) {
      const accepted = await route.fetch();
      expect(accepted.status()).toBe(202);
      await route.abort();
    } else await route.continue();
  });
  await review(page, "pay-001");
  expect(keys).toHaveLength(0);
  await page.getByText("Confirm and run").click();
  await page.getByText("Retry submission").click();
  await expect(detail).toContainText("Succeeded");
  expect(keys[0]).toBeTruthy();
  expect(keys[1]).toBe(keys[0]);
  await expect(detail).toContainText("Attempt 1");
  await expect(detail).toContainText("HTTP 200");
  await expect(detail).toContainText("Trace ID");
  await expect(history.locator(".run")).toHaveCount(1);
  await review(page, "pay-002");
  await page.getByText("Confirm and run").click();
  await expect(detail).toContainText("Payment not paid");
  expect(await history.locator('[aria-pressed="true"]').textContent()).toContain("Failed");
  await expect(history.locator(".run")).toHaveCount(2);
  expect(keys[2]).not.toBe(keys[0]);
  await expect(page.locator("body")).not.toContainText(
    /pay-00|12500|test-secret|input_bytes|fencing_token/,
  );
  await page.screenshot({ path: "test-results/desktop.png", fullPage: true });
  await page.getByLabel("Status filter").selectOption("succeeded");
  await expect(history.locator(".run")).toHaveCount(1);
  await expect(detail).toContainText("Succeeded");
  await page.getByRole("button", { name: "Incidents", exact: true }).click();
  const incident = page.getByRole("region", { name: "Incident details" });
  await expect(incident).toContainText("Payment not paid");
  await expect(page.locator(".metrics")).toContainText("50.0%");
  await incident.getByText("View evidence").click();
  await expect(incident).toContainText("HTTP 200");
  await page.screenshot({ path: "test-results/incidents.png", fullPage: true });
  await incident.getByRole("button", { name: "Acknowledge" }).click();
  await expect(incident).toContainText("Acknowledged");
  await page.setViewportSize({ width: 375, height: 812 });
  await page.screenshot({ path: "test-results/incidents-mobile.png", fullPage: true });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await incident.getByRole("button", { name: "Resolve", exact: true }).click();
  await expect(incident).toContainText("Resolved");
  await expect(incident).not.toContainText(/pay-002|12500|test-secret/);
  await page.getByLabel("Incident filter").selectOption("open");
  await expect(page.getByText("No matching incidents")).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByLabel("Local access token")).toHaveValue("");
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
});

test("a membership switch clears tenant data and hides the run action on mobile", async ({
  page,
}) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await signIn(page, "alex");
  const org = page.getByLabel("Organization");
  await org.selectOption({ label: "North Store" });
  await expect(page.getByRole("button", { name: "Run payment check" })).toBeEnabled();
  await review(page, "pay-001");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByLabel("Workflow filter")).toContainText("Order check");
  await page.screenshot({ path: "test-results/mobile.png", fullPage: true });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await org.selectOption({ label: "South Store" });
  await expect(page.getByText("View only")).toBeVisible();
  await expect(page.getByRole("button", { name: "Run payment check" })).toHaveCount(0);
  await expect(page.getByText("No executions yet")).toBeVisible();
  await expect(page.locator("body")).not.toContainText("Order check");
  await page.getByRole("button", { name: "Incidents", exact: true }).click();
  await expect(page.getByText("No matching incidents")).toBeVisible();
  await expect(page.getByText("View only")).toBeVisible();
  await expect(page.getByRole("button", { name: "Resolve" })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
});

test("a request error can be retried and loss of access hides previous results", async ({
  page,
}) => {
  const list = (url: URL) => url.pathname === "/api/v1/executions";
  await page.route(list, (route) => route.fulfill({ status: 503 }));
  await signIn(page, "sam");
  const history = page.getByRole("region", { name: "Execution history" });
  await expect(history.getByRole("alert")).toContainText("Could not refresh");
  await page.unroute(list);
  await page.getByRole("button", { name: "Refresh" }).click();
  await expect(history.getByRole("alert")).toHaveCount(0);
  await expect(page.getByLabel("Workflow filter")).toContainText("Order check");
  await page.route(list, (route) => route.fulfill({ status: 403 }));
  await page.getByRole("button", { name: "Refresh" }).click();
  await expect(page.getByRole("alert")).toContainText("Access unavailable");
  await expect(page.locator("body")).not.toContainText("Order check");
});

test("an admin previews a corrected mapping and explicitly queues recovery", async ({
  page,
  request,
}) => {
  await signIn(page, "alex");
  await page.getByLabel("Organization").selectOption({ label: "North Store" });
  const headers = {
    Authorization: "Bearer test-secret-alex",
    "X-Organization-ID": await page.getByLabel("Organization").inputValue(),
  };
  const connection = await request.post("/api/v1/connections", {
    headers,
    data: { name: "Verify", base_url: "http://127.0.0.1:18080" },
  });
  const workflow = await request.post("/api/v1/workflows", {
    headers,
    data: { name: "Corrected check" },
  });
  const path = `/api/v1/workflows/${(await workflow.json()).id}`;
  const draft = JSON.parse(readFileSync("../examples/payment-workflow.json", "utf8"));
  const sample = JSON.parse(readFileSync("../examples/payment-preview.json", "utf8"));
  const step = draft.definition.steps[0];
  step.connection_id = (await connection.json()).id;
  async function publish(revision: number, field: string) {
    step.mapping.fields.payment_id.from = field;
    draft.expected_revision = revision - 1;
    expect((await request.put(`${path}/draft`, { headers, data: draft })).status()).toBe(200);
    expect(
      (
        await request.post(`${path}/publish`, { headers, data: { expected_revision: revision } })
      ).status(),
    ).toBe(200);
  }
  await publish(1, "event.missing");
  const receipt = await request.post(`${path}/executions`, {
    headers: { ...headers, "Idempotency-Key": "broken" },
    data: sample.event,
  });
  const run = (await receipt.json()).execution_id;
  await expect
    .poll(
      async () =>
        (await (await request.get(`/api/v1/executions/${run}`, { headers })).json()).status,
    )
    .toBe("failed");
  await publish(2, "event.payment_id");
  await page.getByRole("button", { name: "Incidents", exact: true }).click();
  const panel = page.getByRole("region", { name: "Incident details" });
  await panel.getByText("View evidence").click();
  await panel.getByText("Read fixtures for remaining steps").click();
  await panel.getByLabel("Read fixtures as JSON").fill(JSON.stringify(sample.fixtures));
  await panel.getByRole("button", { name: "Preview and request correction" }).click();
  await expect(panel).toContainText("Awaiting approval");
  page.on("dialog", (dialog) => dialog.accept());
  await panel.getByRole("button", { name: "Approve plan" }).click();
  await panel.getByRole("button", { name: "Apply and queue" }).click();
  await expect(panel.locator(".recovery")).toContainText("Succeeded");
});

test("admin revokes and restores membership, viewer sees only delivery history", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await signIn(page, "alex");
  const org = page.getByLabel("Organization");
  await org.selectOption({ label: "North Store" });
  await page.getByRole("button", { name: "Operations", exact: true }).click();
  const members = page.getByRole("region", { name: "Members" });
  const sam = members.locator("form").filter({ hasText: "Sam ·" });
  await expect(sam).toContainText("Sam · Operator");
  page.on("dialog", (d) => d.accept());
  await sam.getByLabel("Role for Sam").selectOption("");
  await sam.getByRole("button", { name: "Save" }).click();
  await expect(sam).toContainText("Revoked");
  await sam.getByLabel("Role for Sam").selectOption("operator");
  await sam.getByRole("button", { name: "Restore" }).click();
  await expect(sam).toContainText("Sam · Operator");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await org.selectOption({ label: "South Store" });
  await expect(members).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Dead letters" })).toContainText("No dead letters");
});
