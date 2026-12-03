import { expect, test, type Browser, type BrowserContextOptions, type Page } from "@playwright/test";
import { nav, shot } from "./helpers";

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
  await nav(owner).getByRole("link", { name: "Admin" }).click();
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
  await expect(nav(guest).getByRole("link", { name: "Admin" })).toHaveCount(0); // a member

  // Used once, it's gone: not pending any more, and the link says so.
  await owner.reload();
  await expect(owner.getByRole("row", { name: "Nadia" })).toContainText("Member");
  await expect(owner.getByRole("row", { name: email, exact: true })).toHaveCount(0);
  const again = await newPage(browser);
  await again.goto(link);
  await expect(again.getByRole("heading", { name: "This invite can't be used" })).toBeVisible();
  await expect(again.getByRole("alert")).toHaveText("This invite has already been used. Sign in with its email address instead.");
  await shot(again, "invite-used");

  await owner.getByRole("navigation", { name: "Admin" }).getByRole("link", { name: "Admin log" }).click();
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
  await owner.goto("/admin/people");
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

test("sign-up limited to the company's domain: an allowed address joins, another is refused", async ({ browser }) => {
  const owner = await newPage(browser);
  await signInAsOwner(owner);
  try {
    await owner.goto("/admin/people");
    await owner.getByRole("navigation", { name: "Admin" }).getByRole("link", { name: "Sign-in" }).click();
    await expect(owner.getByRole("heading", { name: "Sign-in", level: 1 })).toBeVisible();
    await expect(owner.getByTestId("signup-mode")).toContainText("Anyone who can open AI Chatbot Framework can create an account.");
    await expect(owner.getByTestId("invite-emails")).toContainText("Off. Admins copy each invite link");
    await owner.getByLabel("Add an email domain").fill("@Acme.test");
    await owner.getByRole("button", { name: "Add", exact: true }).click();
    await expect(owner.getByRole("status")).toHaveText("Added acme.test.");
    await expect(owner.getByRole("list", { name: "Allowed email domains" })).toHaveText(/@acme\.test/);
    await expect(owner.getByTestId("signup-mode")).toContainText("People with an email address at one of these domains");
    await shot(owner, "signin-settings");
    await owner.getByLabel("Add an email domain").fill("*.acme.test");
    await owner.getByRole("button", { name: "Add", exact: true }).click();
    await expect(owner.getByRole("alert")).toHaveText("“*.acme.test” isn't a domain. Enter one like example.com.");
    await owner.getByLabel("Add an email domain").fill("");

    const outsider = await newPage(browser);
    await outsider.goto("/");
    await outsider.getByRole("button", { name: "New here? Create an account" }).click();
    await expect(outsider.getByText("Use your email address at acme.test.")).toBeVisible();
    await outsider.getByLabel("Name").fill("Sam");
    await outsider.getByLabel("Email").fill(address("elsewhere.test"));
    await outsider.getByLabel("Password").fill("correct horse battery");
    await outsider.getByRole("button", { name: "Create account" }).click();
    await expect(outsider.getByRole("alert")).toHaveText("Only email addresses at acme.test can sign up here. Ask an admin for an invite.");
    await shot(outsider, "signup-refused");

    await outsider.getByLabel("Email").fill(address("ACME.test"));
    await outsider.getByRole("button", { name: "Create account" }).click();
    await expect(outsider.getByRole("heading", { name: /^Good (morning|afternoon|evening), Sam\.$/ })).toBeVisible();

    await owner.getByRole("button", { name: "Remove acme.test" }).click();
    await expect(owner.getByRole("status")).toHaveText("Removed acme.test.");
    await expect(owner.getByTestId("signup-mode")).toContainText("Anyone who can open");
  } finally {
    await owner.request.put("/api/admin/signin", { data: { allowed_domains: [] } }); // other specs sign up freely
  }
});

for (const [look, options] of [["light", LIGHT], ["phone", PHONE]] as const) {
  test(`invites and sign-in settings: ${look}`, async ({ browser }) => {
    const owner = await newPage(browser, options);
    await signInAsOwner(owner);
    const link = await inviteLink(owner, address());
    await owner.goto("/admin/people");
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
    await owner.goto("/admin/sign-in");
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
