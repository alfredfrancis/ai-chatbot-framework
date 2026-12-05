import { spawn, type ChildProcess } from "node:child_process";
import { createServer } from "node:net";
import { fileURLToPath } from "node:url";
import { expect, test, type Page } from "@playwright/test";
import { expectNoAdmin, nav, openAdmin, shot } from "./helpers";

const root = fileURLToPath(new URL("../..", import.meta.url));
const py = process.env.PYTHON ?? `${root}.venv/bin/python`;

async function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = createServer();
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      srv.close(() => (addr && typeof addr === "object" ? resolve(addr.port) : reject(new Error("no port"))));
    });
  });
}

async function signInAsOwner(page: Page) {
  await page.goto("/");
  await page.getByLabel("Email").fill("owner@example.com");
  await page.getByLabel("Password").fill("owner password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: /^Good (morning|afternoon|evening), Olivia\.$/ })).toBeVisible();
}

test("owner configures OIDC SSO, a colleague signs in with SSO, and SSO-only keeps owner passwords", async ({ browser }) => {
  const oidcPort = await freePort();
  const issuer = `http://127.0.0.1:${oidcPort}`;
  const proc: ChildProcess = spawn(py, ["-m", "tests.fakes.fake_oidc", "--port", String(oidcPort)], {
    cwd: `${root}backend`,
    stdio: "ignore",
  });
  await expect.poll(() => fetch(`${issuer}/.well-known/openid-configuration`).then((r) => r.ok, () => false), { timeout: 15_000 }).toBe(true);

  const owner = await (await browser.newContext()).newPage();
  await signInAsOwner(owner);
  try {
    await owner.goto("/settings/workspace/sign-in");
    await owner.getByLabel(/Provider name/).fill("Acme SSO");
    await owner.getByLabel("Issuer URL").fill(issuer);
    await owner.getByLabel("Client ID").fill("acf-client");
    await owner.getByLabel(/Client secret/).fill("acf-secret");
    await owner.getByRole("button", { name: "Save SSO" }).click();
    await expect(owner.getByRole("status").filter({ hasText: "SSO saved." })).toBeVisible();
    await shot(owner, "sso-admin");

    const colleague = await (await browser.newContext()).newPage();
    await colleague.goto("/");
    await expect(colleague.getByRole("link", { name: "Sign in with Acme SSO" })).toBeVisible();
    await shot(colleague, "sso-login");
    await colleague.getByRole("link", { name: "Sign in with Acme SSO" }).click();
    await expect(colleague.getByRole("heading", { name: "Sign in with Fake IdP" })).toBeVisible();
    await colleague.getByLabel("Email").fill("alice@acme.test");
    await colleague.getByLabel("Name").fill("Alice");
    await colleague.getByRole("button", { name: "Continue to AI Chatbot Framework" }).click();
    await expect(colleague.getByRole("heading", { name: /^Good (morning|afternoon|evening), Alice\.$/ })).toBeVisible();
    await expectNoAdmin(colleague);

    // Enable SSO-only mode: sign-up and member password sign-in hide, owners keep password sign-in.
    await owner.getByRole("switch", { name: "Require SSO for everyone" }).click();
    await owner.getByRole("button", { name: "Save SSO" }).click();
    await expect(owner.getByRole("status").filter({ hasText: "SSO saved." })).toBeVisible();

    const phone = await (await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 })).newPage();
    await phone.goto("/");
    await expect(phone.getByRole("link", { name: "Sign in with Acme SSO" })).toBeVisible();
    await expect(phone.getByRole("button", { name: "New here? Create an account" })).toHaveCount(0);
    await shot(phone, "sso-only-phone");
    await phone.getByRole("button", { name: "Owner sign-in with password" }).click();
    await phone.getByLabel("Email").fill("owner@example.com");
    await phone.getByLabel("Password").fill("owner password");
    await phone.getByRole("button", { name: "Sign in" }).click();
    await expect(phone.getByRole("heading", { name: /^Good (morning|afternoon|evening), Olivia\.$/ })).toBeVisible();

    await owner.goto("/settings/workspace/log");
    await expect(owner.getByRole("row").filter({ hasText: "Joined with SSO" })).toBeVisible();
    await expect(owner.getByRole("row").filter({ hasText: /Configured SSO/ }).first()).toBeVisible();
  } finally {
    await owner.request.delete("/api/admin/signin/sso");
    proc.kill();
  }
});
