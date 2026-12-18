import { createHash, generateKeyPairSync, sign } from "node:crypto";
import { expect, test } from "@playwright/test";

test("Microsoft code exchange binds the verifier to the initiating tab", async ({ page }) => {
  const base = "https://login.microsoftonline.com";
  let challenge = "";
  let exchanged = false;
  let idToken = "";
  const key = generateKeyPairSync("rsa", { modulusLength: 2048 }).privateKey;
  await page.route(`${base}/**`, async (route) => {
    const url = new URL(route.request().url());
    const cors = { "Access-Control-Allow-Origin": "http://127.0.0.1:15173" };
    const tenant = url.pathname.split("/")[1];
    if (url.pathname.endsWith("openid-configuration"))
      return route.fulfill({
        headers: cors,
        json: {
          issuer: `${base}/${tenant}/v2.0`,
          authorization_endpoint: `${base}/${tenant}/authorize`,
          token_endpoint: `${base}/${tenant}/token`,
        },
      });
    if (url.pathname.endsWith("/authorize")) {
      const params = url.searchParams;
      expect(params.get("response_type")).toBe("code");
      expect(params.get("code_challenge_method")).toBe("S256");
      challenge = params.get("code_challenge") ?? "";
      const encode = (value: object) => Buffer.from(JSON.stringify(value)).toString("base64url");
      const claims = {
        sub: "external-alex",
        iss: `${base}/${tenant}/v2.0`,
        aud: params.get("client_id"),
        nonce: params.get("nonce"),
        exp: Math.floor(Date.now() / 1000) + 600,
      };
      const payload = `${encode({ alg: "RS256", typ: "JWT" })}.${encode(claims)}`;
      idToken = `${payload}.${sign("sha256", Buffer.from(payload), key).toString("base64url")}`;
      const redirect = new URL(params.get("redirect_uri") ?? "");
      redirect.searchParams.set("code", "single-use");
      redirect.searchParams.set("state", params.get("state") ?? "");
      return route.fulfill({ status: 302, headers: { location: redirect.href } });
    }
    if (url.pathname.endsWith("/token")) {
      const post = new URLSearchParams(route.request().postData() ?? "");
      expect(post.get("code")).toBe("single-use");
      expect(
        createHash("sha256")
          .update(post.get("code_verifier") ?? "")
          .digest("base64url"),
      ).toBe(challenge);
      exchanged = true;
      return route.fulfill({
        headers: cors,
        json: {
          access_token: process.env.TEST_ACCESS_TOKEN,
          id_token: idToken,
          token_type: "Bearer",
          expires_in: 600,
        },
      });
    }
    return route.abort();
  });
  await page.goto("/");
  await expect(page.getByLabel("Local access token")).toHaveCount(0);
  await page.getByText("Sign in with Microsoft").click();
  const org = page.getByLabel("Organization");
  await expect(org).toBeVisible();
  expect(exchanged).toBeTruthy();
  await org.selectOption({ label: "South Store" });
  await expect(page.getByText("View only")).toBeVisible();
  expect(new URL(page.url()).search).toBe("");
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
  await page.getByLabel("Sign out").click();
  await expect(page.getByText("Sign in with Microsoft")).toBeVisible();
});
