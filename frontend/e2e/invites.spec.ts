import { spawn, type ChildProcess } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test, type Browser, type BrowserContextOptions, type Page } from "@playwright/test";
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

/** The main account from start-acf.sh is the server's owner. */
async function signInAsOwner(page: Page) {
  await page.goto("/");
  await page.getByLabel("Email").fill("owner@example.com");
  await page.getByLabel("Password").fill("owner password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: /^Good (morning|afternoon|evening), Olivia\.$/ })).toBeVisible();
}

async function newPage(browser: Browser, options: BrowserContextOptions = {}) {
  return (await browser.newContext(options)).newPage();
}

let n = 0;
const address = (domain = "example.com") => `invitee-${Date.now()}-${n++}@${domain}`;
const LIGHT = { colorScheme: "light" as const, viewport: { width: 1280, height: 800 }, deviceScaleFactor: 2 };
const PHONE = { colorScheme: "dark" as const, viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 };
const noSideways = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);

/** An invite made through the API (the owner's session), for pages that only need its link. */
async function inviteLink(owner: Page, email: string): Promise<string> {
  const r = await owner.request.post("/api/admin/invites", { data: { email } });
  expect(r.ok()).toBe(true);
  return (await r.json()).link;
}

test("an owner invites someone, copies the link, and they join as a member", async ({ browser }) => {
  const owner = await newPage(browser, { permissions: ["clipboard-read", "clipboard-write"] });
  await signInAsOwner(owner);
  await openAdmin(owner);
  await owner.getByRole("button", { name: "Invite people" }).click();
  const dialog = owner.getByRole("dialog", { name: "Invite someone" });
  await expect(dialog.getByLabel("Email")).toBeFocused();
  await expect(dialog.getByLabel("Email the link to them")).toHaveCount(0); // no SMTP on this server: copy only
  const email = address();
  await dialog.getByLabel("Email").fill(email);
  await expect(dialog.getByLabel("Role")).toHaveValue("member");
  await expect(dialog.getByLabel("Link works for")).toHaveValue("7");
  await shot(owner, "invite-dialog");
  await dialog.getByRole("button", { name: "Create invite" }).click();

  const ready = owner.getByRole("dialog", { name: "Invite ready" });
  const link = await ready.getByLabel(`Invite link for ${email}`).inputValue();
  expect(link).toMatch(/^http:\/\/127\.0\.0\.1:\d+\/invite#[A-Za-z0-9_-]{43}$/);
  await expect(ready).toContainText(`Copy the link and send it to ${email}.`);
  await ready.getByRole("button", { name: "Copy link" }).click();
  await expect(ready.getByRole("button", { name: "Copied" })).toBeVisible();
  expect(await owner.evaluate(() => navigator.clipboard.readText())).toBe(link);
  await shot(owner, "invite-ready");
  await ready.getByRole("button", { name: "Done" }).click();
  await expect(owner.getByRole("row", { name: email })).toContainText("Member");

  // A new person opens the copied link: the address is the invite's, they choose a name and password.
  const guest = await newPage(browser);
  await guest.goto(link);
  await expect(guest.getByRole("heading", { name: "Join AI Chatbot Framework" })).toBeVisible();
  await expect(guest.getByText("Olivia invited you. Choose your name and a password to finish.")).toBeVisible();
  const fixed = guest.getByLabel("Email");
  await expect(fixed).toHaveValue(email);
  await expect(fixed).not.toBeEditable();
  await guest.getByLabel("Name").fill("Nadia");
  await guest.getByLabel("Password").fill("a good password");
  await shot(guest, "invite-accept");
  await guest.getByRole("button", { name: "Create account" }).click();
  await expect(guest.getByRole("heading", { name: /^Good (morning|afternoon|evening), Nadia\.$/ })).toBeVisible();
  expect(new URL(guest.url()).pathname).toBe("/");
  await expectNoAdmin(guest); // a member

  // Used once, it's gone: not pending any more, and the link says so.
  await owner.reload();
  await expect(owner.getByRole("row", { name: "Nadia" })).toContainText("Member");
  await expect(owner.getByRole("row", { name: email, exact: true })).toHaveCount(0);
  const again = await newPage(browser);
  await again.goto(link);
  await expect(again.getByRole("heading", { name: "This invite can't be used" })).toBeVisible();
  await expect(again.getByRole("alert")).toHaveText("This invite has already been used. Sign in with its email address instead.");
  await shot(again, "invite-used");

  await owner.getByRole("navigation", { name: "Settings" }).getByRole("link", { name: "Admin log" }).click();
  const log = owner.getByRole("table");
  await expect(log.getByRole("row").nth(1)).toContainText("Joined with an invite");
  await expect(log.getByRole("row").nth(2)).toContainText("Invited as a member");
  await expect(log.getByRole("row").nth(2)).toContainText(email);
});

test("a revoked invite's link says it was cancelled", async ({ browser }) => {
  const owner = await newPage(browser);
  await signInAsOwner(owner);
  const email = address();
  const link = await inviteLink(owner, email);
  await owner.goto("/settings/workspace/people");
  await owner.getByRole("button", { name: `Revoke the invite for ${email}` }).click();
  await expect(owner.getByRole("status").first()).toHaveText(`The invite for ${email} is revoked.`);
  await expect(owner.getByRole("row", { name: email, exact: true })).toHaveCount(0);
  const guest = await newPage(browser);
  await guest.goto(link);
  await expect(guest.getByRole("heading", { name: "This invite can't be used" })).toBeVisible();
  await expect(guest.getByRole("alert")).toHaveText("This invite was cancelled. Ask an admin for a new one.");
  await guest.getByRole("button", { name: "Go to sign in" }).click();
  await expect(guest.getByRole("heading", { name: "Welcome back" })).toBeVisible();
});

test("without email configured, sign-in settings explain why domains need SMTP", async ({ browser }) => {
  const owner = await newPage(browser);
  await signInAsOwner(owner);
  await owner.goto("/settings/workspace/people");
  await owner.getByRole("navigation", { name: "Settings" }).getByRole("link", { name: "Sign-in" }).click();
  await expect(owner.getByRole("heading", { name: "Sign-in", level: 1 })).toBeVisible();
  await expect(owner.getByTestId("signup-mode")).toContainText("Anyone who can open AI Chatbot Framework can create an account.");
  await expect(owner.getByTestId("invite-emails")).toContainText("Off. Admins copy each invite link");
  await expect(owner.getByLabel("Add an email domain")).toBeDisabled();
  await expect(owner.getByRole("button", { name: "Add", exact: true })).toBeDisabled();
  await expect(owner.locator("#domain-hint")).toContainText("Set up outgoing email (ACF_SMTP_HOST and ACF_SMTP_FROM)");
  const refused = await owner.request.post("/api/admin/signin/domains", { data: { domain: "acme.test" } });
  expect(refused.status()).toBe(409);

  // A malformed %-escape in an invite URL shows an invalid-link message instead of a blank page.
  const guest = await newPage(browser);
  await guest.goto("/invite#%zz");
  await expect(guest.getByRole("heading", { name: "This invite link isn't valid" })).toBeVisible();
});

test("sign-up limited to the company's domain confirms the email address before creating the account", async ({ browser }) => {
  const smtpPort = await freePort();
  const smtpHttpPort = await freePort();
  const appPort = await freePort();
  const dataDir = mkdtempSync(join(tmpdir(), "acf-e2e-smtp-"));
  const procs: ChildProcess[] = [];
  try {
    procs.push(
      spawn(py, ["-m", "tests.fakes.fake_smtp", "--smtp-port", String(smtpPort), "--http-port", String(smtpHttpPort)], {
        cwd: `${root}backend`,
        stdio: "ignore",
      }),
    );
    await expect.poll(() => fetch(`http://127.0.0.1:${smtpHttpPort}/_mails`).then((r) => r.ok, () => false), { timeout: 15_000 }).toBe(true);

    const env = {
      ...process.env,
      ACF_DATA_DIR: dataDir,
      ACF_FRONTEND_DIST: `${root}frontend/dist`,
      ACF_SANDBOX: "local",
      ACF_ALLOW_SIGNUP: "true",
      ACF_ADMIN_EMAIL: "owner@example.com",
      ACF_ADMIN_PASSWORD: "owner password",
      ACF_ADMIN_NAME: "Olivia",
      ACF_PUBLIC_URL: `http://127.0.0.1:${appPort}`,
      ACF_SECRET_KEY: "e2e-secret-key-that-is-long-enough-0000",
      ACF_SMTP_HOST: "127.0.0.1",
      ACF_SMTP_PORT: String(smtpPort),
      ACF_SMTP_TLS: "none",
      ACF_SMTP_FROM: "acf@example.com",
    };
    procs.push(
      spawn(py, ["-m", "uvicorn", "acf.main:app", "--host", "127.0.0.1", "--port", String(appPort), "--log-level", "warning"], {
        cwd: `${root}backend`,
        env,
        stdio: "ignore",
      }),
    );
    await expect.poll(() => fetch(`http://127.0.0.1:${appPort}/api/health`).then((r) => r.ok, () => false), { timeout: 30_000 }).toBe(true);

    const baseURL = `http://127.0.0.1:${appPort}`;
    const owner = await newPage(browser, { baseURL });
    await signInAsOwner(owner);
    await owner.goto("/settings/workspace/sign-in");
    await expect(owner.getByTestId("invite-emails")).toContainText("On. Admins can email an invite link");
    await owner.getByLabel("Add an email domain").fill("@Acme.test");
    await owner.getByRole("button", { name: "Add", exact: true }).click();
    await expect(owner.getByRole("region", { name: "Who can sign up" }).getByRole("status")).toHaveText("Added acme.test.");
    await expect(owner.getByRole("list", { name: "Allowed email domains" })).toHaveText(/@acme\.test/);
    await expect(owner.getByTestId("signup-mode")).toContainText("after confirming it by email");
    await shot(owner, "signin-settings");

    await owner.getByLabel("Add an email domain").fill("*.acme.test");
    await owner.getByRole("button", { name: "Add", exact: true }).click();
    await expect(owner.getByRole("alert")).toHaveText("“*.acme.test” isn't a domain. Enter one like example.com.");
    await owner.getByLabel("Add an email domain").fill("");

    // Removing the last domain asks for confirmation before opening sign-ups to anyone.
    await owner.getByRole("button", { name: "Remove acme.test" }).click();
    const dialog = owner.getByRole("dialog", { name: "Let anyone sign up?" });
    await expect(dialog).toBeVisible();
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(owner.getByRole("list", { name: "Allowed email domains" })).toHaveText(/@acme\.test/);

    const outsider = await newPage(browser, { baseURL });
    await outsider.goto("/");
    await outsider.getByRole("button", { name: "New here? Create an account" }).click();
    await expect(outsider.getByText("Use your email address at acme.test.")).toBeVisible();
    await outsider.getByLabel("Name").fill("Sam");
    await outsider.getByLabel("Email").fill(address("elsewhere.test"));
    await outsider.getByLabel("Password").fill("correct horse battery");
    await outsider.getByRole("button", { name: "Create account" }).click();
    await expect(outsider.getByRole("alert")).toHaveText("Only email addresses at acme.test can sign up here. Ask an admin for an invite.");
    await shot(outsider, "signup-refused");

    const colleague = address("acme.test").toUpperCase();
    await outsider.getByLabel("Email").fill(colleague);
    await outsider.getByRole("button", { name: "Create account" }).click();
    await expect(outsider.getByRole("heading", { name: "Check your email" })).toBeVisible();
    await expect(outsider.getByRole("status")).toContainText(colleague.toLowerCase());

    const inbox = await (await fetch(`http://127.0.0.1:${smtpHttpPort}/_mails`)).json();
    expect(inbox.mails).toHaveLength(1);
    const link = (inbox.mails[0].data.match(/http:\/\/127\.0\.0\.1:\d+\/confirm#\S+/) ?? [])[0];
    expect(link).toBeTruthy();

    const confirm = await newPage(browser, { baseURL });
    await confirm.goto(link);
    await expect(confirm.getByRole("heading", { name: "Confirm your email" })).toBeVisible();
    await expect(confirm.getByLabel("Email")).toHaveValue(colleague.toLowerCase());
    await confirm.getByLabel("Password").fill("wrong password");
    await confirm.getByRole("button", { name: "Confirm and create account" }).click();
    await expect(confirm.getByRole("alert")).toHaveText("That isn't the password you chose when you signed up.");

    await confirm.getByLabel("Password").fill("correct horse battery");
    await confirm.getByRole("button", { name: "Confirm and create account" }).click();
    await expect(confirm.getByRole("heading", { name: /^Good (morning|afternoon|evening), Sam\.$/ })).toBeVisible();

    await owner.getByRole("button", { name: "Remove acme.test" }).click();
    await owner.getByRole("dialog", { name: "Let anyone sign up?" }).getByRole("button", { name: "Remove domain" }).click();
    await expect(owner.getByRole("region", { name: "Who can sign up" }).getByRole("status")).toHaveText("Removed acme.test.");
    await expect(owner.getByTestId("signup-mode")).toContainText("Anyone who can open");
  } finally {
    for (const p of procs) p.kill();
    rmSync(dataDir, { recursive: true, force: true });
  }
});

for (const [look, options] of [["light", LIGHT], ["phone", PHONE]] as const) {
  test(`invites and sign-in settings: ${look}`, async ({ browser }) => {
    const owner = await newPage(browser, options);
    await signInAsOwner(owner);
    const link = await inviteLink(owner, address());
    await owner.goto("/settings/workspace/people");
    await expect(owner.getByRole("heading", { name: "Pending invites" })).toBeVisible();
    expect(await noSideways(owner)).toBe(false);
    await owner.getByRole("button", { name: "Invite people" }).click();
    await owner.getByRole("dialog", { name: "Invite someone" }).getByLabel("Email").fill("someone@example.com");
    await shot(owner, `invite-dialog-${look}`);
    await owner.getByRole("button", { name: "Create invite" }).click();
    await expect(owner.getByRole("dialog", { name: "Invite ready" })).toBeVisible();
    expect(await noSideways(owner)).toBe(false);
    await shot(owner, `invite-ready-${look}`);
    await owner.getByRole("button", { name: "Done" }).click();
    await owner.goto("/settings/workspace/sign-in");
    await expect(owner.getByTestId("signup-mode")).toBeVisible();
    expect(await noSideways(owner)).toBe(false);
    await shot(owner, `signin-settings-${look}`);

    const guest = await newPage(browser, options);
    await guest.goto(link);
    await expect(guest.getByRole("heading", { name: "Join AI Chatbot Framework" })).toBeVisible();
    expect(await noSideways(guest)).toBe(false);
    await shot(guest, `invite-accept-${look}`);
  });
}
