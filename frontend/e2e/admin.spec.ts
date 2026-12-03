import { expect, test, type Browser, type Page } from "@playwright/test";
import { lastAssistant, nav, say, shot, signUp } from "./helpers";

/** The main account from start-acf.sh is the server's owner. */
async function signInAsOwner(page: Page) {
  await page.goto("/");
  await page.getByLabel("Email").fill("owner@example.com");
  await page.getByLabel("Password").fill("owner password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: /^Good (morning|afternoon|evening), Olivia\.$/ })).toBeVisible();
}

async function newPage(browser: Browser, options = {}) {
  return (await browser.newContext(options)).newPage();
}

/** The People page filtered to one person, whose row is returned. */
async function find(page: Page, email: string, name: string) {
  await page.getByLabel("Search people").fill(email);
  await expect(page.getByTestId("people-count")).toHaveText("1 person");
  return page.getByRole("row", { name });
}

async function choose(page: Page, name: string, action: string) {
  await page.getByRole("button", { name: `Actions for ${name}` }).click();
  await page.getByRole("menuitem", { name: action }).click();
}

test("an owner promotes an admin, deactivates and resets members, and the admin log records it", async ({ browser }) => {
  const maya = await newPage(browser);
  const mayaEmail = await signUp(maya, "Maya");
  await say(maya, "reply: still here");
  await expect(lastAssistant(maya)).toContainText("still here");
  const ben = await newPage(browser);
  const benEmail = await signUp(ben, "Ben");

  // A member has no admin area: no menu entry, and the page (and its API) refuse them.
  await expect(nav(ben).getByRole("link", { name: "Admin" })).toHaveCount(0);
  const refused = ben.waitForResponse((r) => r.url().includes("/api/admin/users"));
  await ben.goto("/admin");
  expect((await refused).status()).toBe(403);
  await expect(ben.getByRole("heading", { name: "Only admins can open this page" })).toBeVisible();

  const owner = await newPage(browser);
  await signInAsOwner(owner);
  await nav(owner).getByRole("link", { name: "Admin" }).click();
  await expect(owner.getByRole("heading", { name: "People", level: 1 })).toBeVisible();
  await expect(owner.getByRole("row", { name: "Olivia" })).toContainText("Owner");
  await shot(owner, "95-admin-people");

  // The owner makes Ben an admin; after a reload Ben has the admin area, without the owner's role choices.
  let row = await find(owner, benEmail, "Ben");
  await choose(owner, "Ben", "Make admin");
  await expect(owner.getByRole("status")).toHaveText("Ben is now an admin.");
  await expect(row).toContainText("Admin");
  await ben.goto("/");
  await nav(ben).getByRole("link", { name: "Admin" }).click();
  await expect(ben.getByRole("heading", { name: "People", level: 1 })).toBeVisible();
  await find(ben, mayaEmail, "Maya");
  await ben.getByRole("button", { name: "Actions for Maya" }).click();
  await expect(ben.getByRole("menuitem", { name: "Deactivate" })).toBeVisible();
  await expect(ben.getByRole("menuitem", { name: /^Make / })).toHaveCount(0);
  await ben.keyboard.press("Escape");

  // Deactivating Maya signs her out at once, and she can't sign back in.
  row = await find(owner, mayaEmail, "Maya");
  await choose(owner, "Maya", "Deactivate");
  const ask = owner.getByRole("alertdialog", { name: "Deactivate Maya?" });
  await expect(ask).toBeVisible();
  await expect(ask.getByRole("button", { name: "Cancel" })).toBeFocused();
  await shot(owner, "95b-admin-deactivate");
  await ask.getByRole("button", { name: "Deactivate" }).click();
  await expect(owner.getByRole("status")).toHaveText("Maya is deactivated and signed out.");
  await expect(row).toContainText("Deactivated");
  await expect(maya.getByRole("heading", { name: "Welcome back" })).toBeVisible({ timeout: 30_000 });
  await maya.getByLabel("Email").fill(mayaEmail);
  await maya.getByLabel("Password").fill("correct horse battery");
  await maya.getByRole("button", { name: "Sign in" }).click();
  await expect(maya.getByRole("alert")).toHaveText("This account is deactivated. Ask an admin to turn it back on.");

  // Reactivated, with a password reset: she signs in with the temporary one and must choose her own.
  await choose(owner, "Maya", "Reactivate");
  await expect(owner.getByRole("status")).toHaveText("Maya can sign in again.");
  await choose(owner, "Maya", "Reset password");
  await owner.getByRole("alertdialog", { name: "Reset Maya's password?" }).getByRole("button", { name: "Reset password" }).click();
  const temporary = await owner.getByLabel("Temporary password for Maya").inputValue();
  expect(temporary).toMatch(/^[0-9a-f]{4}(-[0-9a-f]{4}){3}$/);
  await owner.getByRole("button", { name: "Done" }).click();
  await expect(row).toContainText("New password due");

  await maya.getByLabel("Password").fill(temporary);
  await maya.getByRole("button", { name: "Sign in" }).click();
  await expect(maya.getByRole("heading", { name: "Choose a new password" })).toBeVisible();
  await shot(maya, "99-must-change-password");
  await maya.getByLabel("New password", { exact: true }).fill("a new password");
  await maya.getByLabel("New password again").fill("a new password");
  await maya.getByRole("button", { name: "Save and continue" }).click();
  await expect(maya.getByRole("heading", { name: /^Good (morning|afternoon|evening), Maya\.$/ })).toBeVisible();

  // Every change is in the admin log, newest first.
  await owner.getByRole("navigation", { name: "Admin" }).getByRole("link", { name: "Admin log" }).click();
  await expect(owner.getByRole("heading", { name: "Admin log", level: 1 })).toBeVisible();
  const log = owner.getByRole("table");
  await expect(log.getByRole("row").nth(1)).toContainText("Reset the password");
  await expect(log.getByRole("row").nth(2)).toContainText("Reactivated the account");
  await expect(log.getByRole("row").nth(3)).toContainText("Deactivated the account");
  await expect(log).toContainText("Changed role from Member to Admin");
  await expect(log.getByRole("row").nth(1)).toContainText("Olivia");
  await expect(owner.getByRole("link", { name: "Download CSV" })).toHaveAttribute("href", "/api/admin/events.csv");
  await shot(owner, "96-admin-log");
});

test.describe("light mode and phones", () => {
  test("the People page and the admin log in light mode", async ({ browser }) => {
    const page = await newPage(browser, { colorScheme: "light", viewport: { width: 1280, height: 800 }, deviceScaleFactor: 2 });
    await signInAsOwner(page);
    await page.goto("/admin/people");
    await expect(page.getByRole("row", { name: "Olivia" })).toBeVisible();
    await shot(page, "97-admin-people-light");
  });

  test("the People page on a phone", async ({ browser }) => {
    const page = await newPage(browser, { colorScheme: "light", viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 });
    await signInAsOwner(page);
    await page.goto("/admin/people");
    await expect(page.getByRole("row", { name: "Olivia" })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)).toBe(false);
    await shot(page, "98-admin-people-phone");
    const member = page.getByRole("button", { name: /^Actions for / }).first();
    await member.click();
    await expect(page.getByRole("menu")).toBeVisible();
    await shot(page, "98b-admin-actions-phone");
    await page.keyboard.press("Escape");
    await page.goto("/admin/log");
    await expect(page.getByRole("heading", { name: "Admin log", level: 1 })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)).toBe(false);
  });

  test("dark mode on a phone", async ({ browser }) => {
    const page = await newPage(browser, { colorScheme: "dark", viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 });
    await signInAsOwner(page);
    await page.goto("/admin/log");
    await expect(page.getByRole("heading", { name: "Admin log", level: 1 })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth)).toBe(false);
    await shot(page, "98c-admin-log-phone-dark");
  });
});
